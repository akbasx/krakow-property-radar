"""Secondary evidence, unknown neutrality, manual precedence and source parity."""

from datetime import UTC, datetime

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.orm import sessionmaker

from app.database import create_database_engine, initialize_database
from app.database.conversion import listing_to_record, record_to_listing
from app.database.models import ManualListingEnrichment
from app.manual_enrichment import apply_manual_facts, save_manual_facts
from app.models.property_listing import PropertyListing
from app.normalize.buyer_criteria import CRITERIA_COLUMNS, extract_buyer_criteria, secondary_effect
from app.telegram.presentation import buyer_criteria_facts
from tests.test_scoring_calibration import listing, scores


@pytest.mark.parametrize("text,fee,effect", [
    ("Czynsz administracyjny: 780 zł", 780, 3),
    ("Czynsz: 1.800 PLN", 1800, -5),
    ("Opłaty administracyjne 1800 zł", 1800, -5),
    ("Czynsz: 780,50 PLN", 780.5, 3),
    ("Czynsz administracyjny: 780 PLN/miesiąc", 780, 3),
    ("Czynsz 780 zł/rok", None, 0),
    ("", None, 0),
    ("Cena 780000 zł; rata kredytu 780 zł; parking 780 zł; media 780 zł", None, 0),
    ("Czynsz najmu 3500 zł", None, 0),
    ("Czynsz 20 zł/m²", None, 0),
    ("Czynsz: 700 zł; czynsz: 1800 zł", None, 0),
])
def test_fee(text, fee, effect):
    value = listing(description=text)
    assert value.admin_fee_pln_month == fee
    assert secondary_effect(value)[0] == effect


@pytest.mark.parametrize("text,floor,total,elevator,effect", [
    ("Parter", 0, None, None, 0),
    ("Na parterze", 0, None, None, 0),
    ("Piętro: parter/4", 0, 4, None, 0),
    ("Piętro: 4/6. Winda: tak", 4, 6, True, 3),
    ("Na 3 piętrze, bez windy", 3, None, False, -5),
    ("5 piętro. Brak windy", 5, None, False, -7),
    ("5 piętro. Nie ma windy", 5, None, False, -7),
    ("5 piętro. Winda planowana", 5, None, None, 0),
    ("", None, None, None, 0),
    ("3 piętro. Winda: nie. Winda: tak", 3, None, None, 0),
])
def test_floor(text, floor, total, elevator, effect):
    value = listing(description=text)
    assert (value.floor, value.total_floors, value.elevator) == (floor, total, elevator)
    assert secondary_effect(value)[0] == effect


def test_ground_floor_garden_and_unknown_floor_are_not_penalized():
    ground = listing(description="Parter", has_garden=True)
    assert secondary_effect(ground) == (0, (), ())
    assert secondary_effect(listing()) == (0, (), ())
    assert secondary_effect(listing(floor=0))[2]


@pytest.mark.parametrize("text,field,value,effect", [
    ("Przystanek tramwajowy 450 m", "tram_meters", 450, 4),
    ("5 minut do tramwaju", "tram_minutes", 5, 4),
    ("5 minut pieszo do przystanku tramwajowego", "tram_minutes", 5, 4),
    ("Stacja kolejowa 700 metrów", "rail_meters", 700, 4),
    ("Przystanek autobusowy: 300 m", "bus_meters", 300, 2),
    ("Świetna komunikacja, dobrze skomunikowane", "tram_meters", None, 0),
    ("", "bus_meters", None, 0),
    ("Tramwaj 1800 m", "tram_meters", 1800, 0),
    ("Planowany przystanek tramwajowy 300 m", "tram_meters", None, 0),
])
def test_transport(text, field, value, effect):
    home = listing(description=text)
    assert getattr(home, field) == value
    assert secondary_effect(home)[0] == effect


@pytest.mark.parametrize("text,ownership,effect", [
    ("Pełna własność", "full_ownership", 2),
    ("Odrębna własność", "full_ownership", 2),
    ("Spółdzielcze własnościowe prawo", "cooperative_ownership", 0),
    ("Księga wieczysta", "land_register_stated", 2),
    ("Brak KW", "requires_review", 0),
    ("KW nie założono", "requires_review", 0),
    ("Nie jest pełna własność", "requires_review", 0),
    ("Udział w nieruchomości", "requires_review", 0),
    ("Pełna własność; spółdzielcze własnościowe prawo", None, 0),
    ("", None, 0),
])
def test_ownership(text, ownership, effect):
    home = listing(description=text)
    assert home.ownership_type == ownership
    assert secondary_effect(home)[0] == effect


@pytest.mark.parametrize("text,condition,effect", [
    ("Budynek po remoncie", "renovated", 4),
    ("Budynek po generalnym remoncie", "renovated", 4),
    ("Elewacja po remoncie", "renovated", 4),
    ("Remont dachu zakończony", "renovated", 4),
    ("Budynek w dobrym stanie", "good", 2),
    ("Mieszkanie po remoncie", None, 0),
    ("Budynek wymaga generalnego remontu", "needs_major_work", -8),
    ("Elewacja po remoncie; dach wymaga remontu", "mixed", 0),
    ("Budynek nie jest po remoncie", None, 0),
    ("Planowany remont dachu", None, 0),
    ("", None, 0),
])
def test_building(text, condition, effect):
    home = listing(description=text)
    assert home.building_condition == condition
    assert secondary_effect(home)[0] == effect


SOURCES = ("otodom", "olx", "morizon", "gratka", "nieruchomosci_online", "domiporta")
ALL_EVIDENCE = (
    "Czynsz administracyjny: 780 zł; Piętro: 4/6; Winda: tak; "
    "Tramwaj 450 m; Pełna własność; Budynek po remoncie"
)


@pytest.mark.parametrize("source", SOURCES)
def test_source_fairness_and_unchanged_confidence(source):
    unknown = scores(listing(source=source))[1]
    known = scores(listing(source=source, description=ALL_EVIDENCE))[1]
    baseline = scores(listing())[1]
    assert unknown == baseline
    assert known.confidence == baseline.confidence
    assert known.ranking_score == min(100, baseline.ranking_score + 8)
    assert secondary_effect(listing(source=source, description=ALL_EVIDENCE))[0] == 8


def test_backbone_dominates_secondary_bonus():
    enriched = listing(description=ALL_EVIDENCE)
    assert scores(listing())[1].ranking_score > scores(
        enriched.model_copy(update={"has_parking": None})
    )[1].ranking_score
    assert scores(listing(price_pln=700_000))[1].ranking_score > scores(
        listing(price_pln=890_000, description=ALL_EVIDENCE)
    )[1].ranking_score
    assert scores(listing())[1].ranking_score > scores(
        listing(city="Skawina", description=ALL_EVIDENCE)
    )[1].ranking_score


def test_manual_precedence_persistence_conflicts_and_conversion(tmp_path):
    engine = create_database_engine(f"sqlite:///{tmp_path / 'facts.db'}")
    initialize_database(engine)
    initialize_database(engine)
    now = datetime.now(UTC)
    with sessionmaker(engine).begin() as session:
        record = listing_to_record(listing(description=ALL_EVIDENCE),
                                   first_seen_at=now, last_seen_at=now)
        session.add(record)
        session.flush()
        accepted, conflicts = save_manual_facts(session, record.id, {
            "admin_fee_pln_month": 1800, "floor": 5, "elevator": False,
            "ownership_type": "cooperative_ownership", "building_condition": "needs_major_work",
            "tram_meters": 1800,
        }, allow_overwrite=False)
        assert accepted and not conflicts
        accepted, conflicts = save_manual_facts(
            session, record.id, {"admin_fee_pln_month": 600}, allow_overwrite=False
        )
        assert not accepted and conflicts == {"admin_fee_pln_month": 1800}
        manual = session.query(ManualListingEnrichment).one()
        raw = record_to_listing(record)
        effective = apply_manual_facts(raw, manual)
        assert raw.admin_fee_pln_month == 780 and raw.elevator is True
        assert effective.admin_fee_pln_month == 1800 and effective.elevator is False
        assert effective.building_condition == "needs_major_work"
        assert effective.ownership_type == "cooperative_ownership"
        assert secondary_effect(effective)[0] == -12
    engine.dispose()


def test_structured_evidence_is_not_overwritten_by_text():
    home = listing(description=ALL_EVIDENCE, admin_fee_pln_month=1600, elevator=False)
    assert home.admin_fee_pln_month == 1600 and home.elevator is False
    assert len(home.buyer_criteria_cautions) == 2
    assert home.admin_fee_pln_m2 == 20


def test_unknown_omitted_and_useful_facts_are_compact():
    assert buyer_criteria_facts(listing()) == []
    facts = buyer_criteria_facts(listing(description=ALL_EVIDENCE))
    assert len(facts) == 5
    assert "💸 Czynsz 780 PLN" in facts
    assert any("Floor 4/6" in fact and "Elevator" in fact for fact in facts)
    assert "🚋 Tram 450 m" in facts


def test_extractor_never_uses_age_or_unit_work_as_building_evidence():
    assert extract_buyer_criteria("Rok budowy 2025; mieszkanie wyremontowane")[0] == {}
    home = listing(description="Budynek po remoncie", condition=None)
    assert scores(home)[1].detected_condition.value == "unknown"


def test_tenement_building_work_is_not_unit_work():
    home = listing(description="Kamienica wymaga remontu", condition=None)
    assert home.building_condition == "needs_major_work"
    assert scores(home)[1].detected_condition.value == "unknown"


def test_new_model_fields_round_trip():
    home = listing(description=ALL_EVIDENCE)
    again = PropertyListing.model_validate(home.model_dump(exclude={"price_per_m2_pln"}))
    assert again == home


def test_additive_legacy_migration_preserves_facts(tmp_path):
    engine = create_database_engine(f"sqlite:///{tmp_path / 'legacy.db'}")
    initialize_database(engine)
    now = datetime.now(UTC)
    with sessionmaker(engine).begin() as session:
        session.add(listing_to_record(listing(), first_seen_at=now, last_seen_at=now))
    with engine.begin() as connection:
        for table, fields in (
            ("listings", CRITERIA_COLUMNS),
            ("manual_listing_enrichments", {*CRITERIA_COLUMNS, "total_floors"}),
        ):
            for field in fields:
                connection.execute(text(f"ALTER TABLE {table} DROP COLUMN {field}"))
        columns = [column["name"] for column in inspect(connection).get_columns("listings")]
        before = connection.execute(text("SELECT * FROM listings")).all()
    initialize_database(engine)
    initialize_database(engine)
    with engine.connect() as connection:
        after = connection.execute(text("SELECT " + ",".join(columns) + " FROM listings")).all()
        assert before == after
        assert connection.exec_driver_sql("PRAGMA integrity_check").scalar() == "ok"
        assert connection.exec_driver_sql("PRAGMA foreign_key_check").all() == []
    engine.dispose()
