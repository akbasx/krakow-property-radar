"""Precision-first recovery of existing secondary facts, independent of source."""

import pytest
from sqlalchemy.orm import sessionmaker

from app.database import create_database_engine, initialize_database
from app.database.conversion import listing_to_record
from app.database.models import ListingRecord, ManualListingEnrichment
from app.enrichment_proposal import propose
from app.manual_enrichment import save_manual_facts
from app.monitoring import enrichment_proposal
from app.normalize.buyer_criteria import CRITERIA_COLUMNS, extract_buyer_criteria
from tests.test_scoring_calibration import listing


@pytest.mark.parametrize("text,field,value", [
    ("Czynsz: 950.00 zł", "admin_fee_pln_month", 950),
    ("Czynsz do administracji: 780,50 PLN/miesiąc", "admin_fee_pln_month", 780.5),
    ("Opłaty administracyjne 1.028,00 zł", "admin_fee_pln_month", 1028),
    ("Monthly administrative charge: 780 PLN", "admin_fee_pln_month", 780),
    ("Inwestycja pod wynajem. Czynsz administracyjny 650 zł", "admin_fee_pln_month", 650),
    ("Budynek z dwiema windami", "elevator", True),
    ("Elevator: yes", "elevator", True),
    ("Lift: true", "elevator", True),
    ("Elevator: no", "elevator", False),
    ("Bez windy", "elevator", False),
    ("Spółdzielcze-własnościowe mieszkanie", "ownership_type", "cooperative_ownership"),
    ("Własność wyodrębniona", "ownership_type", "full_ownership"),
    ("Forma własności:własność", "ownership_type", "full_ownership"),
    ("Posiada własną księgę wieczystą", "ownership_type", "land_register_stated"),
    ("Wpisana do księgi wieczystej", "ownership_type", "land_register_stated"),
    ("Budynek: blok, z 2008 roku w dobrym stanie; Standard mieszkania: do remontu",
     "building_condition", "good"),
    ("Dom po termomodernizacji", "building_condition", "renovated"),
    ("Wymieniony dach", "building_condition", "renovated"),
    ("Odnowione części wspólne", "building_condition", "renovated"),
    ("W budynku wymieniono instalacje", "building_condition", "renovated"),
    ("Building requires major repair", "building_condition", "needs_major_work"),
    ("Tram stop 400 m", "tram_meters", 400),
    ("5 min walk to tram", "tram_minutes", 5),
    ("Train 800 m", "rail_meters", 800),
    ("PKP 15min", "rail_minutes", 15),
    ("5 min od stacji pkp", "rail_minutes", 5),
    ("Bus stop 200 m", "bus_meters", 200),
    ("Przystanek autobusowy i tramwajowy znajduje się 300 m od budynku",
     "tram_meters", 300),
    ("Przystanek autobusowy i tramwajowy znajduje się 300 m od budynku, "
     "skąd kursują tramwaje do centrum", "bus_meters", 300),
])
def test_explicit_capture(text, field, value):
    facts, _ = extract_buyer_criteria(text)
    assert facts[field] == value


@pytest.mark.parametrize("text,field", [
    ("Parking: 780 zł miesięcznie", "admin_fee_pln_month"),
    ("Media około 780 zł; fundusz remontowy 100 zł", "admin_fee_pln_month"),
    ("Czynsz najmu 3500 zł", "admin_fee_pln_month"),
    ("Wynajem. Czynsz: 3500 zł", "admin_fee_pln_month"),
    ("Rata kredytu 780 zł; koszty życia 1200 zł", "admin_fee_pln_month"),
    ("Czynsz 780 zł za garaż", "admin_fee_pln_month"),
    ("Opłaty administracyjne i media 750 zł", "admin_fee_pln_month"),
    ("Czynsz: 800 zł/rok", "admin_fee_pln_month"),
    ("Brak informacji o kondygnacji", "elevator"),
    ("Winda towarowa", "elevator"),
    ("Service lift: yes", "elevator"),
    ("Goods lift: no", "elevator"),
    ("Budynek będzie miał 3 piętra, z dwiema windami", "elevator"),
    ("Własny kąt na własnych zasadach", "ownership_type"),
    ("Można założyć księgę wieczystą", "ownership_type"),
    ("Czy jest KW?", "ownership_type"),
    ("Pytania o KW proszę kierować do agenta", "ownership_type"),
    ("Przetarg na ustanowienie odrębnej własności", "ownership_type"),
    ("Mieszkanie po remoncie", "building_condition"),
    ("Kuchnia i łazienka po remoncie", "building_condition"),
    ("Mieszkanie: wymienione instalacje", "building_condition"),
    ("Wysoki standard", "building_condition"),
    ("Budynek: blok, mieszkanie w dobrym stanie", "building_condition"),
    ("Planowana termomodernizacja budynku", "building_condition"),
    ("Świetna komunikacja, dobrze skomunikowane, blisko komunikacji", "tram_meters"),
    ("Tramwajem 12 minut do centrum", "tram_minutes"),
    ("Tram 5 min to city centre", "tram_minutes"),
    ("Planowany tram stop 400 m", "tram_meters"),
])
def test_false_positives_stay_unknown(text, field):
    assert field not in extract_buyer_criteria(text)[0]


@pytest.mark.parametrize("source", [
    "otodom", "olx", "morizon", "gratka", "nieruchomosci_online", "domiporta",
])
def test_equivalent_evidence_across_all_sources(source):
    home = listing(source=source, description=(
        "Czynsz do administracji 780 PLN; budynek z dwiema windami; "
        "Spółdzielcze-własnościowe mieszkanie; Budynek: blok w dobrym stanie; "
        "5 min walk to tram"
    ))
    assert (home.admin_fee_pln_month, home.elevator, home.ownership_type,
            home.building_condition, home.tram_minutes) == (
                780, True, "cooperative_ownership", "good", 5
            )


def test_proposals_share_conflict_guards_and_new_field_selection(tmp_path):
    path = tmp_path / "1.txt"
    path.write_text(
        "Czynsz: 950.00 zł; Winda: tak; Bez windy; "
        "Budynek po remoncie; Dach wymaga remontu; PKP 5 min", encoding="utf-8",
    )
    proposal = propose(1, path)
    assert proposal.applicable(set(CRITERIA_COLUMNS)) == {
        "admin_fee_pln_month": 950, "rail_minutes": 5,
    }
    assert set(proposal.ambiguities) == {"elevator", "building_condition"}
    assert enrichment_proposal._fields("admin_fee_pln_month,rail_minutes") == {
        "admin_fee_pln_month", "rail_minutes",
    }


def test_existing_apply_keeps_verified_facts_and_source_rows(tmp_path, monkeypatch):
    database = tmp_path / "facts.db"
    engine = create_database_engine(f"sqlite:///{database}")
    initialize_database(engine)
    home = listing()
    with sessionmaker(engine).begin() as session:
        record = listing_to_record(
            home, first_seen_at=home.fetched_at, last_seen_at=home.fetched_at
        )
        session.add(record)
    with sessionmaker(engine).begin() as session:
        save_manual_facts(session, 1, {"year": 2001, "admin_fee_pln_month": 800},
                          allow_overwrite=False)
    path = tmp_path / "1.txt"
    path.write_text("Czynsz do administracji 950 PLN; Budynek: blok w dobrym stanie",
                    encoding="utf-8")
    monkeypatch.setattr(enrichment_proposal, "_DATABASE_PATH", database)
    assert enrichment_proposal.main([
        "apply", "1", "--file", str(path), "--fields", "admin_fee_pln_month,building_condition",
    ]) == 0
    with sessionmaker(engine)() as session:
        manual = session.query(ManualListingEnrichment).one()
        assert manual.construction_year == 2001
        assert manual.admin_fee_pln_month == 800
        assert manual.building_condition == "good"
        assert session.get(ListingRecord, 1).price_pln == home.price_pln
        assert session.get(ListingRecord, 1).admin_fee_pln_month is None
    engine.dispose()
