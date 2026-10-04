"""Snapshot-derived local-card, identity, preservation and no-side-effect regressions."""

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
    PropertyClusterMember,
)
from app.gmail.parsers.nieruchomosci_online import NieruchomosciOnlineEmailParser
from app.gmail.parsers.nieruchomosci_online_urls import (
    canonical_nieruchomosci_url,
    nieruchomosci_identity,
)
from app.inventory import backfill_audit, backfill_cli
from app.inventory.backfill import parse_all_manual_backfill, parse_manual_backfill
from app.inventory.nieruchomosci_online_html import NieruchomosciOnlineHtmlSnapshotParser
from app.models.property_listing import MarketType, PropertyCondition, PropertyType
from app.telegram.client import TelegramClient
from tests.test_manual_inventory_backfill import OBSERVED_AT, _service
from tests.test_portal_email_parsers import email, portal_card

FIXTURES = Path(__file__).parent / "fixtures"
SOURCE = "nieruchomosci_online"


def _soup(house=False):
    kind = "houses" if house else "apartments"
    return BeautifulSoup((FIXTURES / f"{SOURCE}_{kind}_results.html").read_text(
        encoding="utf-8"), "html.parser")


def _parse(soup):
    return NieruchomosciOnlineHtmlSnapshotParser().parse_html(str(soup), observed_at=OBSERVED_AT)


def _first(soup):
    return soup.select_one("div.tile[data-id]")


def _no_network(monkeypatch):
    monkeypatch.setattr(socket, "create_connection", lambda *a, **k: pytest.fail("network"))
    monkeypatch.setattr(TelegramClient, "send_message", lambda *a, **k: pytest.fail("send"))


@pytest.mark.parametrize("house", [False, True])
def test_real_normal_and_promoted_cards_core_fields_and_optional_facts(house):
    result = _parse(_soup(house))
    assert (result.cards_found, len(result.seeds), result.promoted_cards) == (
        (2, 2, 1) if house else (3, 3, 2)
    )
    listing = result.seeds[0].listing
    assert listing.source == SOURCE
    assert listing.source_listing_id == ("26812795" if house else "26934048")
    assert (listing.price_pln, listing.area_m2, listing.rooms) == (
        (849000, 82.75, 4) if house else (879000, 67.4, 3)
    )
    assert listing.property_type is (PropertyType.HOUSE if house else PropertyType.APARTMENT)
    assert (listing.city, listing.district) == (
        ("Węgrzce Wielkie", None) if house else ("Kraków", "Bieżanów")
    )
    assert listing.floor == (None if house else 8)
    assert listing.total_floors == (None if house else 10)
    assert listing.construction_year == (None if house else 1976)
    assert listing.has_parking is listing.has_garden is listing.condition is None
    assert listing.market_type is (MarketType.PRIMARY if house else MarketType.SECONDARY)
    assert listing.street == (None if house else "ul. Jerzmanowskiego")
    assert all(s.preserve_existing for s in result.seeds)
    assert all(s.listing.source_listing_id.isdigit() for s in result.seeds)


def test_investment_unit_uses_numeric_offer_not_investment_id_and_real_location():
    listing = _parse(_soup()).seeds[1].listing
    assert listing.source_listing_id == "24425897"
    assert (listing.city, listing.district, listing.floor, listing.construction_year) == (
        "Kraków", "Prokocim", 1, None,
    )
    assert listing.area_m2 == 61.16 and listing.rooms == 3
    assert "?" not in listing.url


def test_locality_span_wins_over_neighbourhood_and_search_radius():
    soup = _soup()
    _first(soup).select_one("p.province").clear()
    location = BeautifulSoup('<a>Centralne,</a><span class="margin-right4">Wieliczka</span>'
                             '<span class="distance-a">(Kraków + 3 km)</span>', "html.parser")
    _first(soup).select_one("p.province").append(location)
    listing = _parse(soup).seeds[0].listing
    # The actual portal layout uses direct children; preserve that structure.
    assert listing.city == "Wieliczka"


@pytest.mark.parametrize("house,index", [(False, 0), (False, 1), (True, 0)])
def test_gmail_identity_type_and_canonical_url_match_saved_card(house, index):
    saved = _parse(_soup(house)).seeds[index].listing
    message = email(sender="support@nieruchomosci-online.pl", subject="Nowe ogłoszenia", html=(
        portal_card(saved.url + "?tracking=1#photos", title=saved.title,
                    location=f"{saved.city}, małopolskie", price=f"{saved.price_pln} zł",
                    details=f"{saved.area_m2} m² | Liczba pokoi: {saved.rooms}")
    ))
    gmail = NieruchomosciOnlineEmailParser().parse(message)[0]
    assert (gmail.source, gmail.source_listing_id, gmail.property_type, gmail.url) == (
        saved.source, saved.source_listing_id, saved.property_type, saved.url,
    )


@pytest.mark.parametrize("href", [
    "https://nieruchomosci-online.pl.evil.test/mieszkanie,na-sprzedaz/123.html",
    "https://evilnieruchomosci-online.pl/mieszkanie,na-sprzedaz/123.html",
    "https://krakow.nieruchomosci-online.pl@evil.test/mieszkanie/123.html",
    "https://user:password@krakow.nieruchomosci-online.pl/mieszkanie/123.html",
    "https://krakow.nieruchomosci-online.pl:443/mieszkanie/123.html",
    "https://krakow.nieruchomosci-online.pl:8888/mieszkanie/123.html",
    "https://krakow.nieruchomosci-online.pl:/mieszkanie/123.html",
    "https://evil.test/mieszkanie/123.html",
    "javascript:alert(1)", "data:text/html,test", "file:///mieszkanie/123.html",
    "http://krakow.nieruchomosci-online.pl/mieszkanie/123.html",
    "/mieszkanie/abc.html", "/mieszkanie/0.html", "/mieszkanie/123.html/extra",
    "/mieszkanie%2fescape/123.html", "/mieszkanie/../123.html",
    "/other/../mieszkanie/123.html",
    "/konto/123.html", "/mieszkania/123.html", "/domy/123.html", "/dzialka/123.html",
    "/mieszkanie,dom/123.html", "https://link.nieruchomosci-online.pl/click/opaque",
    "https://krakow.nieruchomosci-online.pl/mieszkanie/123.html\n",
])
def test_url_security_is_shared_with_gmail(href):
    assert canonical_nieruchomosci_url(href) is None
    soup = _soup()
    _first(soup).select_one("h2 a")["href"] = href
    result = _parse(soup)
    assert result.failure_reasons == {"missing_canonical_url": 1}
    message = email(sender="support@nieruchomosci-online.pl", subject="Nowe ogłoszenia", html=(
        portal_card(href, title="Mieszkanie", location="Kraków, małopolskie",
                    price="700000 zł", details="60 m² 3 pokoje")
    ))
    assert NieruchomosciOnlineEmailParser().parse(message) == []


@pytest.mark.parametrize("prefix", [
    "https://krakow.nieruchomosci-online.pl", "", "//krakow.nieruchomosci-online.pl",
])
def test_canonical_query_fragment_and_changed_price_preserve_identity(prefix):
    url = canonical_nieruchomosci_url(prefix + "/mieszkanie,na-sprzedaz/123.html?x=y#photos")
    assert url.endswith("/mieszkanie,na-sprzedaz/123.html")
    assert nieruchomosci_identity(url) == "123"


@pytest.mark.parametrize("selector,reason", [
    ("p.primary-display > span:first-child", "missing_price"),
    ("p.primary-display > span.area", "missing_area"),
    ("p.province", "missing_location"),
    ("h2 a", "missing_title"),
    (".attributes__box--item:has(.icon-data-rooms)", "missing_rooms"),
])
def test_malformed_card_isolated_and_reported(selector, reason):
    soup = _soup()
    node = _first(soup).select_one(selector)
    if selector == "h2 a":
        node.clear()  # Keep the validated URL but remove the required title.
    else:
        node.decompose()
    result = _parse(soup)
    assert len(result.seeds) == 2
    assert reason in result.failure_reasons
    assert "card 1" in result.failure_contexts[0]


@pytest.mark.parametrize("title,description,parking", [
    ("Mieszkanie", "W pobliżu parking i garaż.", None),
    ("Mieszkanie, parking w okolicy", "", None),
    ("Mieszkanie z miejscem parkingowym", "", True),
    ("Mieszkanie z garażem", "", True),
    ("Mieszkanie", "Miejsce parkingowe: tak", True),
    ("Mieszkanie", "Brak przynależnego miejsca parkingowego.", False),
])
def test_parking_requires_listing_specific_evidence(title, description, parking):
    soup = _soup()
    card = _first(soup)
    card.select_one("h2 a").string = title
    card.select_one("p.desc").string = description
    assert _parse(soup).seeds[0].listing.has_parking is parking


@pytest.mark.parametrize("text,condition", [
    ("Nowe mieszkanie", None), ("Stan deweloperski", PropertyCondition.DEVELOPER_STANDARD),
    ("Po remoncie", PropertyCondition.FULLY_RENOVATED),
    ("Po generalnym remoncie", PropertyCondition.FULLY_RENOVATED),
    ("Gotowe do zamieszkania", PropertyCondition.FULLY_RENOVATED),
    ("Do remontu", PropertyCondition.NEEDS_RENOVATION),
])
def test_shared_condition_semantics(text, condition):
    soup = _soup()
    _first(soup).select_one("p.desc").string = text
    assert _parse(soup).seeds[0].listing.condition is condition


def test_ground_floor_and_missing_optional_facts():
    soup = _soup()
    card = _first(soup)
    card.select_one("h2 a").string = "Mieszkanie"
    card.select_one("p.desc").string = ""
    card.select_one(".attributes__box--item:has(.icon-data-year-built)").decompose()
    card.select_one(".attributes__box--item:has(.icon-data-floor) p").string = "Piętro: parter / 3"
    card.attrs.pop("data-market-type")
    listing = _parse(soup).seeds[0].listing
    assert (listing.floor, listing.total_floors) == (0, 3)
    assert listing.market_type is MarketType.UNKNOWN
    assert all(getattr(listing, field) is None for field in [
        "condition", "construction_year", "street", "has_parking", "has_garden",
        "has_balcony", "has_terrace",
    ])


@pytest.mark.parametrize("house", [False, True])
def test_archived_cards_are_never_seeded_even_with_valid_urls(house):
    soup = _soup(house)
    card = _first(soup)
    card["data-pie"] = "archive"
    result = _parse(soup)
    assert result.failure_reasons == {"archived_listing": 1}
    card.select_one("h2 a").unwrap()  # Observed archives have spans instead of links.
    assert _parse(soup).failure_reasons == {"archived_listing": 1}


def test_main_card_boundary_ignores_sidebar_footer_editorial_and_navigation():
    soup = _soup()
    copied = deepcopy(_first(soup))
    for tag in ["aside", "footer", "nav", "article"]:
        extra = soup.new_tag(tag)
        extra.append(deepcopy(copied))
        soup.select_one(".column-container").append(extra)
    soup.body.append(deepcopy(copied))
    assert _parse(soup).cards_found == 3


@pytest.mark.parametrize("change", ["heading", "wrapper", "rental"])
def test_ambiguous_or_unrecognized_page_is_rejected(change):
    soup = _soup()
    if change == "rental":
        soup.h1.string = "Mieszkania do wynajęcia Kraków"
    elif change == "heading":
        soup.select_one("#main-sub").append(deepcopy(soup.h1))
    else:
        soup.select_one("section.tiles").append(deepcopy(soup.select_one("#tilesWrapper")))
    with pytest.raises(ValueError):
        _parse(soup)


@pytest.mark.parametrize("change,reason", [
    ("rooms", "conflicting_rooms"), ("title", "conflicting_rooms"),
    ("usable", "conflicting_usable_area"), ("marker", "ambiguous_identity"),
    ("type", "property_type_conflict"),
])
def test_explicit_contradictions_are_skipped(change, reason):
    soup = _soup(house=True)
    card = _first(soup)
    if change == "rooms":
        card.select_one("p.desc").string = "Liczba pokoi: 3"
    elif change == "title":
        card.select_one("h2 a").string = "Dom 5-pokojowy"
    elif change == "usable":
        card.select_one("p.desc").string = "Powierzchnia użytkowa: 65 m², działka 147 m²"
    elif change == "marker":
        card["data-id"] = "a99999"
    else:
        soup.h1.string = "Mieszkania na sprzedaż Kraków"
    result = _parse(soup)
    assert reason in result.failure_reasons


@pytest.mark.parametrize("unit", ["m", "m2", "m²"])
def test_saved_house_teaser_usable_area_contradiction_with_or_without_superscript(unit):
    soup = _soup(True)
    _first(soup).select_one("p.desc").string = (
        f"Powierzchnia całkowita 82,75 m2, natomiast użytkowej 65 {unit}. Działka 147 m2."
    )
    assert _parse(soup).failure_reasons == {"conflicting_usable_area": 1}


def test_duplicate_same_identity_changed_price_is_one_candidate(tmp_path):
    soup = _soup()
    _first(soup).insert_after(deepcopy(_first(soup)))
    assert (_parse(soup).cards_found, _parse(soup).duplicates) == (4, 1)
    (tmp_path / "first.html").write_text(str(soup), encoding="utf-8")
    _first(soup).select_one("p.primary-display > span").string = "700 000 zł"
    (tmp_path / "again.html").write_text(str(soup), encoding="utf-8")
    result = parse_manual_backfill(SOURCE, tmp_path, observed_at=OBSERVED_AT)
    assert (result.cards_found, len(result.seeds), result.within_file_duplicates,
            result.across_file_duplicates) == (8, 3, 2, 3)


@pytest.mark.parametrize("conflict", [False, True])
def test_mixed_folder_and_cross_type_identity_conflict(tmp_path, conflict):
    directory = tmp_path / SOURCE
    directory.mkdir()
    apartment, house = _soup(), _soup(True)
    if conflict:
        identity = _parse(apartment).seeds[0].listing.source_listing_id
        card = _first(house)
        card["data-id"] = "a" + identity
        card.select_one("h2 a")["href"] = f"https://krakow.nieruchomosci-online.pl/dom/" \
            f"{identity}.html"
    (directory / "apartments.html").write_text(str(apartment), encoding="utf-8")
    (directory / "houses.html").write_text(str(house), encoding="utf-8")
    result = parse_all_manual_backfill(tmp_path, observed_at=OBSERVED_AT)
    assert result.failure_reasons.get("identity_type_conflict", 0) == int(conflict)
    assert len(result.seeds) == 5 - int(conflict)


def test_sparse_import_preserves_rich_monitored_row_and_creates_no_events(tmp_path, monkeypatch):
    _no_network(monkeypatch)
    engine, repository, service = _service(tmp_path)
    seeds = _parse(_soup()).seeds
    rich = seeds[0].listing.model_copy(update={
        "price_pln": 720000, "has_parking": True, "has_garden": True,
        "has_balcony": True, "has_terrace": False, "street": "Verified street",
        "construction_year": 2020, "floor": 2, "condition": PropertyCondition.MODERN,
        "title": "Verified title", "district": "Verified district",
        "url": seeds[0].listing.url + "?rich=1",
    })
    repository.upsert_observation(rich, observed_at=OBSERVED_AT)
    before = repository.get_listing(SOURCE, rich.source_listing_id).model_dump()
    monkeypatch.setattr(repository, "upsert_observation", lambda *a, **k: pytest.fail("event"))
    service.import_seeds(seeds)
    service.import_seeds(seeds)
    assert repository.get_listing(SOURCE, rich.source_listing_id).model_dump() == before
    with repository.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(PriceHistoryRecord)) == 0
        assert session.scalar(select(func.count()).select_from(NotificationOutboxRecord)) == 0
        assert session.scalar(select(func.count()).select_from(PropertyClusterMember)) == 3
        assert session.scalar(select(func.count()).select_from(ListingRecord).where(
            ListingRecord.inventory_origin == "SEEDED")) == 2
    engine.dispose()


@pytest.mark.parametrize("stored_id,stored_type,exit_code", [
    ("26934048", "apartment", 0), ("wrong-id", "apartment", 2),
    ("26934048", "house", 2),
])
def test_dry_run_uses_only_read_only_db_and_flags_identity_type_conflicts(
    tmp_path, monkeypatch, capsys, stored_id, stored_type, exit_code,
):
    database = tmp_path / "audit.db"
    listing = _parse(_soup()).seeds[0].listing
    with sqlite3.connect(database) as c:
        c.execute("CREATE TABLE listings(id,source,source_listing_id,url,property_type)")
        c.execute("INSERT INTO listings VALUES(1,?,?,?,?)", (
            SOURCE, stored_id, listing.url, stored_type,
        ))
    monkeypatch.setattr(backfill_audit, "DATABASE_PATH", database)
    for name in ("initialize_database", "create_database_engine", "delivery_lock"):
        monkeypatch.setattr(backfill_cli, name, lambda *a, **k: pytest.fail("write path"))
    _no_network(monkeypatch)
    before = hashlib.sha256(database.read_bytes()).digest()
    assert backfill_cli.main(["--source", SOURCE, "--path", str(
        FIXTURES / f"{SOURCE}_apartments_results.html"), "--dry-run"]) == exit_code
    assert hashlib.sha256(database.read_bytes()).digest() == before
    output = capsys.readouterr().out
    assert "EXPLICIT NIERUCHOMOSCI ONLINE IDS (unique): 3" in output
    assert "EXISTING PRODUCTION NIERUCHOMOSCI ONLINE RECORDS: 1" in output
    if exit_code:
        assert "STOP:" in output


def test_unreadable_file_does_not_stop_valid_source_files(tmp_path):
    (tmp_path / "valid.html").write_text(str(_soup()), encoding="utf-8")
    (tmp_path / "broken.html").write_bytes(b"\xff\x00")
    result = parse_manual_backfill(SOURCE, tmp_path)
    assert result.files_failed == 1 and len(result.seeds) == 3
