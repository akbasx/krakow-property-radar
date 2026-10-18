from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

from app.database import ListingRepository, create_database_engine, initialize_database
from app.database.models import (
    ListingRecord,
    ManualListingEnrichment,
    NotificationOutboxRecord,
    PriceHistoryRecord,
)
from app.enrichment_proposal import Confidence, propose
from app.monitoring import enrichment_proposal
from app.sources.mock import MockSourceAdapter


def _proposal(tmp_path: Path, text: str):
    file = tmp_path / "1214.txt"
    file.write_text(text, encoding="utf-8")
    return propose(1214, file)


def test_conservative_polish_fact_extraction(tmp_path: Path) -> None:
    proposal = _proposal(
        tmp_path,
        """Rok budowy: 2026
        Parter/3. Winda. Miejsce parkingowe w garażu.
        Stan mieszkania: deweloperski. Taras i ogródek.
        """,
    )

    assert proposal.facts["year"].value == 2026
    assert proposal.facts["floor"].value == 0
    assert proposal.facts["elevator"].value is True
    assert proposal.facts["parking"].value == "confirmed"
    assert proposal.facts["condition"].value == "developer_standard"
    assert proposal.facts["terrace"].value is True
    assert proposal.facts["garden"].value is True
    assert proposal.facts["garden_legal_status"].value == "unknown"
    assert proposal.facts["garden_legal_status"].confidence is Confidence.LOW


def test_numeric_floor_negative_elevator_and_silence(tmp_path: Path) -> None:
    proposal = _proposal(tmp_path, "Piętro: 2. Brak windy. Balkon.")

    assert proposal.facts["floor"].value == 2
    assert proposal.facts["elevator"].value is False
    assert proposal.facts["balcony"].value is True
    assert proposal.facts["terrace"].value is None


def test_parking_and_condition_mappings_are_explicit(tmp_path: Path) -> None:
    no_parking = _proposal(tmp_path, "Bez miejsca parkingowego. Mieszkanie po generalnym remoncie.")
    needs_work = _proposal(tmp_path, "Wymaga remontu.")

    assert no_parking.facts["parking"].value == "not_available"
    assert no_parking.facts["condition"].value == "fully_renovated"
    assert needs_work.facts["condition"].value == "needs_renovation"
    assert needs_work.facts["parking"].value is None


def test_exclusive_garden_requires_explicit_use_evidence(tmp_path: Path) -> None:
    proposal = _proposal(tmp_path, "Ogródek do wyłącznego korzystania.")

    assert proposal.facts["garden_legal_status"].value == "exclusive_use"
    assert proposal.facts["garden_legal_status"].confidence is Confidence.HIGH


def test_conflicting_balcony_and_garden_terrace_is_ambiguous(tmp_path: Path) -> None:
    proposal = _proposal(tmp_path, "Balkon o powierzchni 79 m². Ogródek z tarasem 79 m².")

    assert proposal.facts["balcony"].value is None
    assert proposal.facts["balcony"].ambiguous is True
    assert proposal.ambiguities == ("balcony",)


def test_structured_balcony_conflicts_with_inflected_garden_terrace(tmp_path: Path) -> None:
    proposal = _proposal(
        tmp_path,
        "Powierzchnia dodatkowa: balkon (79 m\u00b2). Ogr\u00f3dka z tarasem.",
    )

    assert proposal.facts["garden"].value is True
    assert proposal.facts["garden"].confidence is Confidence.HIGH
    assert proposal.facts["terrace"].value is True
    assert proposal.facts["terrace"].confidence is Confidence.HIGH
    assert proposal.facts["balcony"].value is None
    assert proposal.facts["balcony"].ambiguous is True


def test_inflected_garden_and_terrace_forms_are_explicit(tmp_path: Path) -> None:
    for text in ("Ogr\u00f3d z tarasem.", "Ogr\u00f3dek z tarasem."):
        proposal = _proposal(tmp_path, text)
        assert proposal.facts["garden"].value is True
        assert proposal.facts["terrace"].value is True


def test_nonconflicting_outdoor_facts_remain_available(tmp_path: Path) -> None:
    balcony = _proposal(tmp_path, "Balkon.")
    both = _proposal(tmp_path, "Balkon i taras.")
    silence = _proposal(tmp_path, "Trzy pokoje w Krakowie.")

    assert balcony.facts["balcony"].value is True
    assert balcony.ambiguities == ()
    assert (both.facts["balcony"].value, both.facts["terrace"].value) == (True, True)
    assert both.ambiguities == ()
    assert all(silence.facts[field].value is None for field in ("balcony", "terrace", "garden"))


def test_explicit_address_section_is_preferred_over_title_street(tmp_path: Path) -> None:
    proposal = _proposal(
        tmp_path,
        "Mieszkanie, ul. Glogera Zobacz na mapie. "
        "Adres: Glogera, Pr\u0105dnik Bia\u0142y, Krak\u00f3w. W pobli\u017cu: park.",
    )

    assert proposal.facts["address"].value == "Glogera, Pr\u0105dnik Bia\u0142y, Krak\u00f3w"


def test_address_stops_at_the_next_structured_label(tmp_path: Path) -> None:
    for address in (
        "Kliny, Krak\u00f3w, ma\u0142opolskie",
        "Ryba\u0142towska, Pr\u0105dnik Bia\u0142y, Krak\u00f3w, ma\u0142opolskie",
    ):
        proposal = _proposal(
            tmp_path,
            f"Adres: {address}\nOtoczenie: osiedle blok\u00f3w mieszkalnych, las",
        )
        assert proposal.facts["address"].value == address


def test_inflected_balcony_with_terrace_is_explicit_and_not_ambiguous(tmp_path: Path) -> None:
    proposal = _proposal(tmp_path, "Na sprzeda\u017c mieszkanie z tarasem i balkonem.")

    assert proposal.facts["balcony"].value is True
    assert proposal.facts["terrace"].value is True
    assert proposal.ambiguities == ()


def test_balkonem_is_explicit_balcony_evidence(tmp_path: Path) -> None:
    assert _proposal(tmp_path, "Mieszkanie z balkonem.").facts["balcony"].value is True


def test_structured_and_inflected_positive_balcony_evidence_agree(tmp_path: Path) -> None:
    for description in ("z balkonami", "z balkonem"):
        proposal = _proposal(
            tmp_path,
            f"Powierzchnia dodatkowa: balkon (5,50 m²). Mieszkanie {description}.",
        )
        assert proposal.facts["balcony"].value is True
        assert proposal.facts["balcony"].confidence is Confidence.HIGH
        assert proposal.ambiguities == ()


def test_explicit_negative_balcony_conflicts_with_positive_evidence(tmp_path: Path) -> None:
    proposal = _proposal(tmp_path, "Powierzchnia dodatkowa: balkon. Bez balkonu.")

    assert proposal.facts["balcony"].value is None
    assert proposal.facts["balcony"].ambiguous is True


def test_balcony_silence_and_terrace_do_not_imply_balcony(tmp_path: Path) -> None:
    for text in ("Trzy pokoje.", "Mieszkanie z tarasem."):
        assert _proposal(tmp_path, text).facts["balcony"].value is None


def test_qualified_negative_parking_overrides_a_neutral_field_label(tmp_path: Path) -> None:
    for text in (
        "Miejsce parkingowe: brak przynależnego miejsca parkingowego",
        "Miejsce parkingowe: brak miejsca parkingowego",
    ):
        proposal = _proposal(tmp_path, text)
        assert proposal.facts["parking"].value == "not_available"
        assert proposal.facts["parking"].confidence is Confidence.HIGH


def test_parking_requires_explicit_availability_evidence(tmp_path: Path) -> None:
    assert _proposal(tmp_path, "Miejsce parkingowe: tak").facts["parking"].value == "confirmed"
    assert _proposal(tmp_path, "Miejsce parkingowe: -").facts["parking"].value is None
    assert _proposal(tmp_path, "W pobliżu parking publiczny.").facts["parking"].value is None


def test_mixed_explicit_parking_evidence_is_ambiguous(tmp_path: Path) -> None:
    proposal = _proposal(tmp_path, "Miejsce parkingowe: tak. Bez miejsca parkingowego.")

    assert proposal.facts["parking"].value is None
    assert proposal.facts["parking"].ambiguous is True


def test_unknown_structured_condition_does_not_block_descriptive_developer_standard(
    tmp_path: Path,
) -> None:
    for unknown in ("-", "brak informacji"):
        proposal = _proposal(
            tmp_path,
            f"Stan mieszkania: {unknown}\nLokal w stanie deweloperskim.",
        )
        assert proposal.facts["condition"].value == "developer_standard"
        assert proposal.facts["condition"].confidence is Confidence.HIGH


def test_primary_market_alone_does_not_imply_developer_standard(tmp_path: Path) -> None:
    proposal = _proposal(tmp_path, "Rynek: pierwotny. Nowe mieszkanie w Krakowie.")

    assert proposal.facts["condition"].value is None


def test_otodom_standalone_header_location_is_a_high_confidence_address(tmp_path: Path) -> None:
    proposal = _proposal(
        tmp_path,
        "Nowe mieszkanie\n"
        "Leona Petra\u017cyckiego, Olszyny, D\u0119bniki, Krak\u00f3w, ma\u0142opolskie\n"
        "Miejsca w pobli\u017cu\nMieszkanie na sprzeda\u017c",
    )

    assert proposal.facts["address"].value == (
        "Leona Petra\u017cyckiego, Olszyny, D\u0119bniki, Krak\u00f3w, ma\u0142opolskie"
    )
    assert proposal.facts["address"].confidence is Confidence.HIGH


def test_later_agency_and_similar_listing_locations_do_not_override_header(tmp_path: Path) -> None:
    main = "Leona Petra\u017cyckiego, Olszyny, D\u0119bniki, Krak\u00f3w, ma\u0142opolskie"
    proposal = _proposal(
        tmp_path,
        f"{main}\nMieszkanie na sprzeda\u017c\n"
        "ul. Hetmana 17A, Grzeg\u00f3rzki, Krak\u00f3w, ma\u0142opolskie\n"
        "Zbo\u017cowa 12, Wieliczka, wielicki, ma\u0142opolskie",
    )

    assert proposal.facts["address"].value == main


def test_ambiguous_header_locations_remain_unknown(tmp_path: Path) -> None:
    proposal = _proposal(
        tmp_path,
        "Pierwsza 1, Kliny, Krak\u00f3w, ma\u0142opolskie\n"
        "Druga 2, D\u0119bniki, Krak\u00f3w, ma\u0142opolskie\n"
        "Mieszkanie na sprzeda\u017c",
    )

    assert proposal.facts["address"].value is None
    assert proposal.facts["address"].ambiguous is True
    assert "address" in proposal.ambiguities


def _database(tmp_path: Path):
    path = tmp_path / "proposal.db"
    engine = create_database_engine(f"sqlite:///{path}")
    initialize_database(engine)
    repository = ListingRepository(sessionmaker(engine, expire_on_commit=False))
    listing = MockSourceAdapter().fetch_listings()[0]
    repository.upsert_observation(listing, observed_at=datetime(2026, 9, 20, tzinfo=UTC))
    with repository.session_factory() as session:
        record = session.scalar(select(ListingRecord))
        assert record is not None
        listing_id = record.id
    return engine, repository, path, listing_id


def test_propose_command_is_read_only(tmp_path: Path, monkeypatch, capsys) -> None:
    engine, repository, path, listing_id = _database(tmp_path)
    file = tmp_path / f"{listing_id}.txt"
    file.write_text("Rok budowy: 2026. Winda.", encoding="utf-8")
    monkeypatch.setattr(enrichment_proposal, "_DATABASE_PATH", path)

    assert enrichment_proposal.main(["propose", str(listing_id), "--file", str(file)]) == 0

    with repository.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(ManualListingEnrichment)) == 0
        assert session.scalar(select(func.count()).select_from(NotificationOutboxRecord)) == 0
        assert session.scalar(select(func.count()).select_from(PriceHistoryRecord)) == 0
    assert "NOT APPLIED" in capsys.readouterr().out
    engine.dispose()


def test_apply_only_writes_manual_facts_and_preserves_existing_values(
    tmp_path: Path, monkeypatch
) -> None:
    engine, repository, path, listing_id = _database(tmp_path)
    with repository.session_factory.begin() as session:
        session.add(
            ManualListingEnrichment(
                listing_id=listing_id,
                verified_at=datetime.now(UTC),
                updated_at=datetime.now(UTC),
                address="Existing exact address",
            )
        )
    file = tmp_path / f"{listing_id}.txt"
    file.write_text("Rok budowy: 2026. Winda.", encoding="utf-8")
    monkeypatch.setattr(enrichment_proposal, "_DATABASE_PATH", path)

    assert enrichment_proposal.main(["apply", str(listing_id), "--file", str(file)]) == 0

    with repository.session_factory() as session:
        manual = session.scalar(select(ManualListingEnrichment))
        record = session.get(ListingRecord, listing_id)
        assert manual is not None and record is not None
        assert (manual.construction_year, manual.elevator) == (2026, True)
        assert manual.address == "Existing exact address"
        assert record.construction_year == 2020
        assert session.scalar(select(func.count()).select_from(NotificationOutboxRecord)) == 0
        assert session.scalar(select(func.count()).select_from(PriceHistoryRecord)) == 0
    engine.dispose()


def test_apply_refuses_overwrite_unless_explicit(tmp_path: Path, monkeypatch) -> None:
    engine, repository, path, listing_id = _database(tmp_path)
    with repository.session_factory.begin() as session:
        session.add(
            ManualListingEnrichment(
                listing_id=listing_id,
                verified_at=datetime.now(UTC),
                updated_at=datetime.now(UTC),
                elevator=False,
            )
        )
    file = tmp_path / f"{listing_id}.txt"
    file.write_text("Winda.", encoding="utf-8")
    monkeypatch.setattr(enrichment_proposal, "_DATABASE_PATH", path)

    assert enrichment_proposal.main(["apply", str(listing_id), "--file", str(file)]) == 0
    with repository.session_factory() as session:
        assert session.scalar(select(ManualListingEnrichment)).elevator is False
    assert enrichment_proposal.main(
        ["apply", str(listing_id), "--file", str(file), "--allow-overwrite"]
    ) == 0
    with repository.session_factory() as session:
        assert session.scalar(select(ManualListingEnrichment)).elevator is True
    engine.dispose()


def test_batch_proposal_is_sorted_and_read_only(tmp_path: Path, monkeypatch, capsys) -> None:
    engine, repository, path, _ = _database(tmp_path)
    directory = tmp_path / "batch"
    directory.mkdir()
    (directory / "20.txt").write_text("Winda.", encoding="utf-8")
    (directory / "3.txt").write_text("Brak windy.", encoding="utf-8")
    monkeypatch.setattr(enrichment_proposal, "_DATABASE_PATH", path)

    assert enrichment_proposal.main(["batch-propose", "--path", str(directory)]) == 0

    output = capsys.readouterr().out
    assert output.index("DB 3") < output.index("DB 20")
    with repository.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(ManualListingEnrichment)) == 0
    engine.dispose()
