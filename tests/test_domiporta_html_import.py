"""Deterministic saved-card, identity, preservation and side-effect regressions."""

import hashlib
import socket
import sqlite3
from copy import deepcopy
from pathlib import Path

import pytest
from bs4 import BeautifulSoup
from sqlalchemy import func, select

from app.database.models import (
    ListingRecord,
    NotificationOutboxRecord,
    PriceHistoryRecord,
    RecommendationRecord,
)
from app.inventory import backfill_audit, backfill_cli
from app.inventory.backfill import parse_all_manual_backfill, parse_manual_backfill
from app.inventory.domiporta_html import (
    DomiportaHtmlSnapshotParser,
    canonical_domiporta_url,
    domiporta_identity,
)
from app.inventory.service import InventoryService
from app.models.property_listing import MarketType, PropertyCondition, PropertyType
from app.telegram.client import TelegramClient
from tests.test_manual_inventory_backfill import OBSERVED_AT, _service

FIXTURES = Path(__file__).parent / "fixtures"
PATH = "/nieruchomosci/sprzedam-mieszkanie-krakow-65m2/156921251"


@pytest.fixture(autouse=True)
def no_network_or_telegram(monkeypatch):
    def fail(*args, **kwargs):
        pytest.fail("Domiporta local import must not use network or Telegram")
    monkeypatch.setattr(socket, "create_connection", fail)
    monkeypatch.setattr(socket.socket, "connect", fail)
    monkeypatch.setattr(TelegramClient, "send_message", fail)


def _soup(house=False, single=False):
    kind = "houses" if house else "apartments"
    soup = BeautifulSoup((FIXTURES / f"domiporta_{kind}_results.html").read_text(
        encoding="utf-8"), "html.parser")
    if single:
        for card in soup.select("li.grid-item")[1:]:
            card.decompose()
    return soup


def _parse(soup):
    return DomiportaHtmlSnapshotParser().parse_html(str(soup), observed_at=OBSERVED_AT)


def _first(soup):
    return soup.select_one("article.sneakpeak")


@pytest.mark.parametrize("house", [False, True])
def test_snapshot_normal_promoted_multiple_cards_and_core_fields(house):
    parsed = _parse(_soup(house))
    assert (parsed.cards_found, len(parsed.seeds), parsed.failures, parsed.promoted_cards) == (
        (2, 2, 0, 1) if house else (3, 3, 0, 1)
    )
    listing = parsed.seeds[0].listing
    assert listing.source == "domiporta"
    assert listing.source_listing_id == ("156819059" if house else "156921251")
    assert listing.property_type is (PropertyType.HOUSE if house else PropertyType.APARTMENT)
    assert (listing.price_pln, listing.area_m2, listing.rooms) == (
        (829000, 94.14, 4) if house else (849000, 65.49, 3)
    )
    assert (listing.city, listing.district) == (
        ("Kłaj", None) if house else ("Kraków", "Prądnik Biały")
    )
    assert listing.title
    assert listing.price_per_m2_pln == round(listing.price_pln / listing.area_m2, 2)
    assert listing.url.startswith("https://www.domiporta.pl/nieruchomosci/sprzedam-")
    assert all(seed.preserve_existing for seed in parsed.seeds)
    assert listing.floor is listing.total_floors is listing.construction_year is None
    assert listing.market_type is MarketType.UNKNOWN


def test_new_development_unit_id_and_never_title_or_price_identity():
    seed = _parse(_soup()).seeds[2]
    assert seed.listing.source_listing_id == "dprp-685314"
    assert seed.listing.url.endswith("/nowe/ogloszenie/lodzka_krakow_685314")
    assert seed.listing.property_type is PropertyType.APARTMENT
    assert seed.listing.district is None  # Łódzka is not proven to be a district.


def test_promoted_copy_preserves_identity_and_deduplicates():
    soup = _soup(single=True)
    duplicate = deepcopy(soup.select_one("li.grid-item"))
    badge = soup.new_tag("span", attrs={"class": "sneakpeak__type--blue"})
    badge.string = "WYRÓŻNIONE"
    duplicate.select_one("figure").append(badge)
    soup.ul.append(duplicate)
    parsed = _parse(soup)
    assert (parsed.cards_found, len(parsed.seeds), parsed.duplicates, parsed.promoted_cards) == (
        2, 1, 1, 1,
    )


def test_distinct_new_development_units_never_collapse_into_one_project():
    soup = _soup()
    unit = deepcopy(soup.select("li.grid-item")[2])
    unit.article["data-detail-id"] = "/DPRP/685316"
    for link in unit.select("a[href]"):
        link["href"] = link["href"].replace("685314", "685316")
    soup.ul.append(unit)
    parsed = _parse(soup)
    assert len(parsed.seeds) == 4
    assert parsed.seeds[-1].listing.source_listing_id == "dprp-685316"


@pytest.mark.parametrize("raw", [PATH, "https://domiporta.pl" + PATH,
                                 "https://www.domiporta.pl:443" + PATH,
                                 PATH + "?utm_source=x#saved"])
def test_canonical_url_and_query_fragment_stability(raw):
    assert canonical_domiporta_url(raw) == "https://www.domiporta.pl" + PATH
    assert domiporta_identity(raw) == "156921251"


@pytest.mark.parametrize("raw", [
    "https://domiporta.pl.evil.example" + PATH, "https://evil.domiporta.pl" + PATH,
    "https://evil.example" + PATH, "https://domiporta.pl@evil.example" + PATH,
    "https://user:password@domiporta.pl" + PATH, "https://user@domiporta.pl" + PATH,
    "https://www.domiporta.pl:80" + PATH, "https://www.domiporta.pl:444" + PATH,
    "https://www.domiporta.pl:" + PATH, "https://[broken" + PATH,
    "http://domiporta.pl" + PATH, "javascript:alert(1)", "data:text/html,test",
    "file:///D:/snapshot.html", "//www.domiporta.pl" + PATH,
    "https://www.domiporta.pl/mieszkanie/sprzedam/malopolskie/krakow",
    "https://www.domiporta.pl/nieruchomosci/wynajme-mieszkanie-krakow/156921251",
    PATH + "/extra", PATH + "/", PATH.replace("156921251", "0"),
    PATH.replace("sprzedam-mieszkanie-krakow", "../sprzedam-mieszkanie-krakow"),
    PATH.replace("krakow", "krakow%2fadmin"), PATH + "\n", "https://domiporta.pl\\evil" + PATH,
    "/nowe/ogloszenie/lodzka_krakow", "/nowe/ogloszenie/anything_0",
])
def test_url_security_rejects_unsafe_host_scheme_credentials_port_and_path(raw):
    assert canonical_domiporta_url(raw) is None
    assert domiporta_identity(raw) is None


@pytest.mark.parametrize("selector,reason", [
    (".sneakpeak__price_value", "missing_price"),
    (".sneakpeak__details_item--area", "missing_area"),
    (".sneakpeak__details_item--room", "missing_rooms"),
    (".sneakpeak__title--inblock", "missing_location"),
    ("h2.sneakpeak__title--bold", "missing_title"),
])
def test_incomplete_card_skips_without_page_wide_fallback(selector, reason):
    soup = _soup(single=True)
    for node in _first(soup).select(selector):
        node.decompose()
    parsed = _parse(soup)
    assert not parsed.seeds
    assert parsed.failure_reasons == {reason: 1}


@pytest.mark.parametrize("selector,value,reason", [
    (".sneakpeak__price_value", "799 000 zł", "conflicting_price"),
    (".sneakpeak__details_item--area", "85 m2", "conflicting_area"),
    (".sneakpeak__details_item--room", "4", "conflicting_rooms"),
    (".sneakpeak__details_item--price", "500 zł/m2", "conflicting_price_per_m2"),
])
def test_repeated_mobile_desktop_representations_must_agree(selector, value, reason):
    soup = _soup(single=True)
    _first(soup).select(selector)[-1].string = value
    parsed = _parse(soup)
    assert parsed.failure_reasons == {reason: 1}
    assert not parsed.seeds


@pytest.mark.parametrize("text,reason", [
    ("Liczba pokoi: 5", "conflicting_rooms"),
    ("Mieszkanie 4-pokojowe", "conflicting_rooms"),
    ("Mieszkanie o pow. 85 m2", "conflicting_usable_area"),
    ("Cena całkowita: 799 000 zł", "conflicting_price"),
])
def test_title_or_snippet_contradiction_is_skipped(text, reason):
    soup = _soup(single=True)
    _first(soup).select_one("p.sneakpeak__description").string = text
    assert _parse(soup).failure_reasons == {reason: 1}


def test_house_plot_is_not_usable_area_and_explicit_contradiction_skips():
    soup = _soup(house=True, single=True)
    assert _parse(soup).seeds[0].listing.area_m2 == 94.14
    _first(soup).select_one("p.sneakpeak__description").string = "Powierzchnia użytkowa: 119m2"
    assert _parse(soup).failure_reasons == {"conflicting_usable_area": 1}


@pytest.mark.parametrize("description,title,expected", [
    ("Parking w okolicy; w pobliżu garaż i sklepy.", "Mieszkanie", None),
    ("Agencja oferuje parking dla klientów.", "Mieszkanie", None),
    ("Agencja parking: tak dla klientów.", "Mieszkanie", None),
    ("W okolicy parking: tak.", "Mieszkanie", None),
    ("", "Mieszkanie obok budynku z garażem", None),
    ("Parking: tak. Parking: nie.", "Mieszkanie", None),
    ("", "Mieszkanie z miejscem parkingowym", True),
    ("", "Dom z garażem", True),
    ("Do mieszkania przynależy miejsce postojowe.", "Mieszkanie", True),
    ("Parking: tak", "Mieszkanie", True),
    ("Brak miejsca parkingowego", "Mieszkanie", False),
    ("Parking: nie", "Dom z garażem", False),
])
def test_only_card_local_affirmative_parking(description, title, expected):
    soup = _soup(single=True)
    _first(soup).select_one("p.sneakpeak__description").string = description
    _first(soup).select_one("h2").string = title
    assert _parse(soup).seeds[0].listing.has_parking is expected


def test_editorial_statistics_sidebar_navigation_footer_and_other_card_cannot_leak():
    soup = _soup()
    first = _first(soup)
    first.select_one("p.sneakpeak__description").string = "Spokojna okolica."
    first.select_one("h2").string = "Mieszkanie"
    other = soup.select("article.sneakpeak")[1]
    other.select_one("p.sneakpeak__description").string = "Parking: tak. Stan deweloperski."
    fake = deepcopy(first)
    fake.select_one("p.sneakpeak__description").string = "Parking: tak. Rok budowy: 2020"
    for tag in ("section", "nav", "footer", "aside", "header"):
        container = soup.new_tag(tag)
        container.append(deepcopy(fake))
        soup.body.append(container)
    parsed = _parse(soup)
    assert parsed.cards_found == 3
    listing = parsed.seeds[0].listing
    assert listing.has_parking is listing.condition is listing.construction_year is None
    assert parsed.seeds[1].listing.has_parking is True


@pytest.mark.parametrize("text,expected", [
    ("Stan deweloperski", PropertyCondition.DEVELOPER_STANDARD),
    ("Nowe budownictwo", None), ("Nowy dom", None),
    ("Po remoncie", PropertyCondition.FULLY_RENOVATED),
    ("Po generalnym remoncie", PropertyCondition.FULLY_RENOVATED),
    ("Gotowe do zamieszkania", PropertyCondition.FULLY_RENOVATED),
    ("Do remontu", PropertyCondition.NEEDS_RENOVATION),
])
def test_shared_corrected_condition_semantics(text, expected):
    soup = _soup(single=True)
    _first(soup).select_one("h2").string = "Oferta"
    _first(soup).select_one("p.sneakpeak__description").string = text
    assert _parse(soup).seeds[0].listing.condition is expected


def test_unknown_optional_facts_remain_unknown():
    soup = _soup(single=True)
    _first(soup).select_one("h2").string = "Mieszkanie"
    _first(soup).select_one("p.sneakpeak__description").string = ""
    listing = _parse(soup).seeds[0].listing
    for field in ("has_parking", "condition", "floor", "total_floors", "construction_year",
                  "street", "has_balcony", "has_terrace", "has_garden"):
        assert getattr(listing, field) is None


@pytest.mark.parametrize("text,expected", [
    ("ul. Petrażyckiego - eleganckie mieszkanie", "ul. Petrażyckiego"),
    ("Kraków - ul. Sło...", None),
    ("ul. Domagały Mieszkanie na drugim piętrze", None),
])
def test_only_complete_explicit_street_evidence_is_retained(text, expected):
    soup = _soup(single=True)
    _first(soup).select_one("p.sneakpeak__description").string = text
    assert _parse(soup).seeds[0].listing.street == expected


def test_malformed_link_and_ambiguous_card_marker_are_skipped():
    soup = _soup(single=True)
    _first(soup)["data-detail-id"] = "other"
    assert _parse(soup).failure_reasons == {"ambiguous_identity": 1}
    soup = _soup(single=True)
    _first(soup).select_one("a[href]")["href"] = "https://domiporta.pl.evil.example" + PATH
    assert _parse(soup).failure_reasons == {"missing_canonical_url": 1}


def test_unit_marker_conflict_and_duplicate_links_are_not_guessed():
    soup = _soup()
    soup.select("article.sneakpeak")[2]["data-detail-id"] = "/DPRP/999999"
    assert _parse(soup).failure_reasons == {"ambiguous_identity": 1}
    soup = _soup(single=True)
    _first(soup).select_one("a[href]")["href"] = PATH.replace("156921251", "156921252")
    assert _parse(soup).failure_reasons == {"ambiguous_identity": 1}


def test_mixed_folder_and_within_across_file_dedup_changed_price(tmp_path):
    soup = _soup(single=True)
    soup.ul.append(deepcopy(soup.select_one("li.grid-item")))
    (tmp_path / "apartments_p1.html").write_text(str(soup), encoding="utf-8")
    changed = _soup(single=True)
    for n in changed.select(".sneakpeak__price_value"):
        n.string = "800 000 zł"
    for n in changed.select(".sneakpeak__details_item--price"):
        n.string = "12 216 zł/m2"
    for n in changed.select("a[href]"):
        n["href"] += "?tracking=changed#offer"
    (tmp_path / "apartments_p2.html").write_text(str(changed), encoding="utf-8")
    (tmp_path / "houses_p1.html").write_text(str(_soup(house=True)), encoding="utf-8")
    parsed = parse_manual_backfill("domiporta", tmp_path, observed_at=OBSERVED_AT)
    assert (parsed.files_processed, parsed.cards_found, len(parsed.seeds)) == (3, 5, 3)
    assert (parsed.within_file_duplicates, parsed.across_file_duplicates) == (1, 1)
    assert parsed.card_failures == 0
    assert {s.listing.property_type for s in parsed.seeds} == {PropertyType.APARTMENT,
                                                            PropertyType.HOUSE}
    root = tmp_path / "all"
    (root / "domiporta").mkdir(parents=True)
    (root / "domiporta" / "page.html").write_text(str(changed), encoding="utf-8")
    assert parse_all_manual_backfill(root).seeds[0].listing.source == "domiporta"


def test_page_url_visible_type_and_cross_file_identity_type_conflicts(tmp_path, monkeypatch):
    apartment = _soup(single=True)
    house = _soup(house=True, single=True)
    for n in house.select("a[href]"):
        n["href"] = n["href"].replace("156819059", "156921251")
    _first(house)["data-detail-id"] = "156921251"
    (tmp_path / "apartments.html").write_text(str(apartment), encoding="utf-8")
    (tmp_path / "houses.html").write_text(str(house), encoding="utf-8")
    result = parse_manual_backfill("domiporta", tmp_path)
    assert result.failure_reasons == {"identity_type_conflict": 1}
    def fail(*args, **kwargs):
        pytest.fail("Conflicting identity/type must not reach database import")
    monkeypatch.setattr(backfill_cli, "create_database_engine", fail)
    assert backfill_cli.main(["--source", "domiporta", "--path", str(tmp_path)]) == 2
    for n in apartment.select("a[href]"):
        n["href"] = n["href"].replace("sprzedam-mieszkanie-", "sprzedam-dom-")
    assert _parse(apartment).failure_reasons == {"property_type_conflict": 1}


def test_preserve_richer_existing_facts_and_seeded_import_has_no_side_effects(tmp_path):
    seed = _parse(_soup(single=True)).seeds[0]
    engine, repository, service = _service(tmp_path)
    rich = seed.listing.model_copy(update={
        "title": "Richer title and detailed interior", "description": "Richer location details",
        "url": seed.listing.url + "?original=rich", "district": "Prądnik Biały",
        "street": "ul. Słomczyńskiego", "has_parking": True, "parking_description": "Included",
        "condition": PropertyCondition.FULLY_RENOVATED, "construction_year": 2022,
        "floor": 2, "total_floors": 3, "has_balcony": True, "has_terrace": True,
        "has_garden": True,
    })
    repository.upsert_seeded_inventory(rich, first_seen_at=OBSERVED_AT, last_seen_at=OBSERVED_AT)
    result = service.import_seeds([seed])
    assert (result.created, result.updated) == (0, 1)
    saved = repository.get_listing("domiporta", rich.source_listing_id)
    for field in ("title", "description", "url", "district", "street", "has_parking",
                  "parking_description", "condition", "construction_year", "floor",
                  "total_floors", "has_balcony", "has_terrace", "has_garden"):
        assert getattr(saved, field) == getattr(rich, field)
    second_seed = _parse(_soup()).seeds[1]
    assert service.import_seeds([second_seed]).created == 1
    with repository.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(ListingRecord).where(
            ListingRecord.inventory_origin == "SEEDED")) == 2
        for model in (PriceHistoryRecord, NotificationOutboxRecord, RecommendationRecord):
            assert session.scalar(select(func.count()).select_from(model)) == 0
    assert repository.get_price_history("domiporta", rich.source_listing_id) == []
    engine.dispose()


def test_dry_run_without_db_comparison_never_opens_database_or_imports(tmp_path, monkeypatch,
                                                                   capsys):
    (tmp_path / "page.html").write_text(str(_soup()), encoding="utf-8")
    def fail(*args, **kwargs):
        pytest.fail("Parser-only dry-run accessed DB/import")
    monkeypatch.setattr(sqlite3, "connect", fail)
    monkeypatch.setattr(backfill_audit, "_compare_existing", fail)
    monkeypatch.setattr(backfill_cli, "create_database_engine", fail)
    monkeypatch.setattr(InventoryService, "import_seeds", fail)
    assert backfill_cli.main(["--source", "domiporta", "--path", str(tmp_path), "--dry-run",
                             "--skip-db-comparison"]) == 0
    output = capsys.readouterr().out
    assert "RAW CARDS: 3" in output
    assert "EXPLICIT DOMIPORTA IDS (unique): 3" in output
    assert "no database opened" in output


def test_default_dry_run_is_read_only_on_explicit_test_database(tmp_path, monkeypatch):
    database = tmp_path / "isolated.db"
    with sqlite3.connect(database) as connection:
        connection.execute(
            "CREATE TABLE listings (id, source, source_listing_id, url, property_type)"
        )
    before = hashlib.sha256(database.read_bytes()).digest()
    monkeypatch.setattr(backfill_audit, "DATABASE_PATH", database)
    (tmp_path / "page.html").write_text(str(_soup()), encoding="utf-8")
    assert backfill_cli.main(["--source", "domiporta", "--path", str(tmp_path), "--dry-run"]) == 0
    assert hashlib.sha256(database.read_bytes()).digest() == before


def test_rental_or_ambiguous_page_context_is_not_accepted():
    soup = _soup()
    soup.title.string = "Mieszkania do wynajęcia"
    with pytest.raises(ValueError, match="sale search"):
        _parse(soup)
    soup = _soup()
    soup.body.append(deepcopy(soup.select_one(".listing__container")))
    with pytest.raises(ValueError, match="ambiguous"):
        _parse(soup)
