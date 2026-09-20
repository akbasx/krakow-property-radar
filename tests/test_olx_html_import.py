"""Local-only OLX saved-search parsing and inventory import tests."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

from app.config_loader import load_search_profile
from app.database import ListingRepository, create_database_engine, initialize_database
from app.database.models import ListingRecord, NotificationOutboxRecord, PriceHistoryRecord
from app.filters import HardFilterEngine
from app.inventory.backfill import parse_manual_backfill
from app.inventory.olx_html import OlxHtmlSnapshotParser
from app.inventory.service import InventoryService
from app.models.property_listing import PropertyType

OBSERVED_AT = datetime.now(UTC) - timedelta(minutes=1)


def card(
    identity: str = "1099343792",
    *,
    href: str = "/d/oferta/mieszkanie-CID3-ID1coR10.html?search_reason=search",
    title: str = "Mieszkanie 3 pokoje w D\u0119bniki",
    price: str = "725 000 z\u0142",
    location: str = "Krak\u00f3w, D\u0119bniki",
    area: str = "78,5 m\u00b2",
    details: str = "",
) -> str:
    return f'''<div data-cy="l-card" id="{identity}">
      <a data-testid="card-title-link" href="{href}">{title}</a>
      <p>{price}</p>{details}<p>{location} - 20 września 2026</p><p>{area} - 9 235 zł/m²</p>
    </div>'''


def page(
    *cards: str,
    canonical: str = "https://www.olx.pl/nieruchomosci/mieszkania/sprzedaz/",
) -> str:
    return (
        f'<html><head><link rel="canonical" href="{canonical}"></head>'
        f'<body>{"".join(cards)}</body></html>'
    )


def service(tmp_path: Path):
    engine = create_database_engine(f"sqlite:///{tmp_path / 'olx.db'}")
    initialize_database(engine)
    repository = ListingRepository(sessionmaker(engine, expire_on_commit=False))
    return engine, repository, InventoryService(
        repository, HardFilterEngine(load_search_profile("config/search_profile.yaml"))
    )


def test_native_olx_card_extracts_explicit_facts_and_canonical_identity() -> None:
    seed = OlxHtmlSnapshotParser().parse_html(page(card()), observed_at=OBSERVED_AT).seeds[0]

    assert seed.listing.source == "olx"
    assert seed.listing.source_listing_id == "1099343792"
    assert seed.listing.url == "https://www.olx.pl/d/oferta/mieszkanie-CID3-ID1coR10.html"
    assert seed.listing.price_pln == 725_000
    assert seed.listing.area_m2 == 78.5
    assert seed.listing.rooms == 3
    assert (seed.listing.city, seed.listing.district) == ("Krak\u00f3w", "D\u0119bniki")


def test_house_context_and_tracking_variants_keep_one_native_identity() -> None:
    parser = OlxHtmlSnapshotParser()
    first = parser.parse_html(
        page(card(), canonical="https://www.olx.pl/nieruchomosci/domy/sprzedaz/"),
        observed_at=OBSERVED_AT,
    ).seeds[0]
    changed = parser.parse_html(
        page(card(href="/d/oferta/mieszkanie-CID3-ID1coR10.html?utm_source=saved")),
        observed_at=OBSERVED_AT,
    ).seeds[0]

    assert first.listing.property_type is PropertyType.HOUSE
    assert first.listing.source_listing_id == changed.listing.source_listing_id


def test_malformed_card_without_explicit_rooms_is_skipped() -> None:
    result = OlxHtmlSnapshotParser().parse_html(
        page(card(title="Mieszkanie w D\u0119bniki")), observed_at=OBSERVED_AT
    )

    assert (result.cards_found, result.failures, result.seeds) == (1, 1, [])


def test_card_bound_structured_room_count_has_highest_precedence() -> None:
    result = OlxHtmlSnapshotParser().parse_html(
        page(
            card(
                title="Rodzinne mieszkanie",
                details='<span data-room-count="4">unknown label</span><p>3 pokoje</p>',
            )
        ),
        observed_at=OBSERVED_AT,
    )

    assert result.seeds[0].listing.rooms == 4


def test_card_bound_labeled_room_value_is_explicit_structured_data() -> None:
    result = OlxHtmlSnapshotParser().parse_html(
        page(card(title="Rodzinne mieszkanie", details="<dl><dt>Liczba pokoi</dt><dd>3</dd></dl>")),
        observed_at=OBSERVED_AT,
    )

    assert result.seeds[0].listing.rooms == 3


def test_rendered_room_parameter_precedes_explicit_title() -> None:
    result = OlxHtmlSnapshotParser().parse_html(
        page(card(title="Mieszkanie 3 pokoje", details="<p>4 pokoje</p>")),
        observed_at=OBSERVED_AT,
    )

    assert result.seeds[0].listing.rooms == 4


def test_explicit_title_variants_are_accepted_but_ambiguous_copy_is_not() -> None:
    parser = OlxHtmlSnapshotParser()
    three_rooms = parser.parse_html(
        page(card(title="Mieszkanie 3 pokoje")), observed_at=OBSERVED_AT
    )
    four_rooms = parser.parse_html(
        page(card(identity="1099343793", title="Mieszkanie 4-pokojowe")),
        observed_at=OBSERVED_AT,
    )
    ambiguous = parser.parse_html(
        page(card(title="Przestronne rodzinne mieszkanie")), observed_at=OBSERVED_AT
    )

    assert three_rooms.seeds[0].listing.rooms == 3
    assert four_rooms.seeds[0].listing.rooms == 4
    assert ambiguous.seeds == []
    assert ambiguous.failure_reasons == {"missing_rooms": 1}


def test_skip_diagnostics_count_each_missing_explicit_field() -> None:
    result = OlxHtmlSnapshotParser().parse_html(
        page(
            card(title="Mieszkanie bez parametrów"),
            card(identity="1099343793", title="Mieszkanie 3 pokoje", price="Cena na zapytanie"),
        ),
        observed_at=OBSERVED_AT,
    )

    assert result.failures == 2
    assert result.failure_reasons == {"missing_rooms": 1, "missing_price": 1}


def test_otodom_linked_card_reuses_otodom_identity_without_overwriting_existing_record(
    tmp_path: Path,
) -> None:
    engine, repository, importer = service(tmp_path)
    otodom = OlxHtmlSnapshotParser().parse_html(
        page(card(href="https://www.otodom.pl/pl/oferta/known-home-IDabc123")),
        observed_at=OBSERVED_AT,
    ).seeds[0]
    richer = otodom.listing.model_copy(update={"title": "Richer Otodom title", "rooms": 4})
    repository.upsert_seeded_inventory(
        richer, first_seen_at=OBSERVED_AT, last_seen_at=OBSERVED_AT
    )

    summary = importer.import_seeds([otodom])

    assert (summary.created, summary.updated) == (0, 1)
    record = repository.get_listing("otodom", "IDabc123")
    assert record is not None and (record.title, record.rooms) == ("Richer Otodom title", 4)
    assert len(repository.list_listings()) == 1
    engine.dispose()


def test_overlap_and_repeat_import_are_idempotent_without_history_or_notifications(
    tmp_path: Path,
) -> None:
    directory = tmp_path / "olx"
    directory.mkdir()
    (directory / "olx_mieszkania_01.html").write_text(page(card()), encoding="utf-8")
    (directory / "olx_mieszkania_02.html").write_text(
        page(card(href="/d/oferta/mieszkanie-CID3-ID1coR10.html?utm_campaign=overlap")),
        encoding="utf-8",
    )
    parsed = parse_manual_backfill("olx", directory, observed_at=OBSERVED_AT)
    engine, repository, importer = service(tmp_path)

    first = importer.import_seeds(parsed.seeds)
    second = importer.import_seeds(parsed.seeds)

    assert (parsed.cards_found, len(parsed.seeds), parsed.duplicates) == (2, 1, 1)
    assert (first.created, second.updated) == (1, 1)
    with repository.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(ListingRecord)) == 1
        assert session.scalar(select(func.count()).select_from(PriceHistoryRecord)) == 0
        assert session.scalar(select(func.count()).select_from(NotificationOutboxRecord)) == 0
    engine.dispose()
