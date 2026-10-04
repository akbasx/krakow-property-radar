"""Gratka snapshot identity, validation, preservation, and read-only audit regressions."""

import hashlib
import socket
import sqlite3
from pathlib import Path

import pytest
from bs4 import BeautifulSoup
from sqlalchemy import func, select

from app.database.models import NotificationOutboxRecord, PriceHistoryRecord
from app.gmail.parsers.gratka import GratkaEmailParser
from app.inventory import backfill_audit, backfill_cli
from app.inventory.backfill import parse_manual_backfill
from app.inventory.gratka_html import (
    GratkaHtmlSnapshotParser,
    canonical_gratka_url,
    gratka_identity,
)
from app.models.property_listing import PropertyCondition, PropertyType
from app.telegram.client import TelegramClient
from tests.test_manual_inventory_backfill import OBSERVED_AT, _service
from tests.test_portal_email_parsers import email, portal_card, tracking

FIXTURE = Path(__file__).parent / "fixtures/gratka_search_results.html"


def _html(*, house=False, field=None, value=None, description=None, href=None):
    soup = BeautifulSoup(FIXTURE.read_text(encoding="utf-8"), "html.parser")
    if house:
        soup.select_one("h1").string = "Domy na sprzedaż Kraków"
        soup.select_one('.breadcrumb-wrapper a')["href"] = "/nieruchomosci/domy"
        soup.select_one(".listing__pagination").decompose()
        for c in soup.select('a.property-card[data-cy="propertyUrl"]'):
            c["href"] = c["href"].replace("/mieszkanie-", "/dom-")
        for n in soup.select('[data-cy="cardPropertyInfoFloor"]'):
            n.decompose()
    card = soup.select_one('a.property-card[data-cy="propertyUrl"]')
    if field:
        card.select_one(f'[data-cy="{field}"]').string = value
    if description is not None:
        node = soup.new_tag("div", attrs={"class": "description__content"})
        node.string = description
        card.append(node)
    if href:
        card["href"] = href
    return str(soup)


def _parse(**kwargs):
    return GratkaHtmlSnapshotParser().parse_html(_html(**kwargs), observed_at=OBSERVED_AT)


@pytest.mark.parametrize("house", [False, True])
def test_normal_promoted_cards_core_fields_type_identity_and_unknowns(house):
    parsed = _parse(house=house)
    assert (parsed.cards_found, len(parsed.seeds), parsed.promoted_cards) == (2, 2, 1)
    first, second = [s.listing for s in parsed.seeds]
    assert first.source == "gratka" and first.source_listing_id == "49177743"
    assert first.property_type is (PropertyType.HOUSE if house else PropertyType.APARTMENT)
    assert (first.price_pln, first.area_m2, first.rooms) == (730000, 66, 3)
    assert (first.city, first.district) == ("Kraków", "Dębniki")
    assert "?" not in first.url and "#" not in first.url
    assert first.has_parking is first.has_garden is first.has_balcony is first.has_terrace is None
    assert first.condition is first.construction_year is None
    assert first.floor == (None if house else 1)
    assert second.area_m2 == 86.54 and second.has_balcony is True
    assert second.condition is PropertyCondition.DEVELOPER_STANDARD
    assert second.has_parking is True and second.construction_year == 2026
    assert all(s.preserve_existing for s in parsed.seeds)


@pytest.mark.parametrize("house", [False, True])
def test_email_and_saved_html_share_numeric_identity(house):
    saved = _parse(house=house).seeds[0].listing
    message = email(sender="powiadomienia@gratka.pl", subject="Odkryj ofertę", html=portal_card(
        tracking("gratka.pl", saved.url), title="Dom Kraków" if house else "Mieszkanie Kraków",
        location="Kraków, Dębniki", price="730 000 zł", details="66 m² 3 pokoje",
    ))
    gmail = GratkaEmailParser().parse(message)[0]
    assert (gmail.source, gmail.source_listing_id, gmail.property_type) == (
        saved.source, saved.source_listing_id, saved.property_type,
    )


@pytest.mark.parametrize("house", [False, True])
def test_oi_valid_url_is_diagnostic_only_and_never_seeded(house):
    kind = "dom" if house else "mieszkanie"
    href = f"/nieruchomosci/{kind}-krakow/oi/49066859?x=y#photos"
    canonical = canonical_gratka_url(href)
    assert canonical is not None
    assert gratka_identity(canonical) == "49066859"
    parsed = _parse(house=house, href=href)
    assert len(parsed.seeds) == 1  # The other /ob/ card is unaffected.
    assert parsed.seeds[0].listing.source_listing_id == "48998507"
    assert parsed.failure_reasons == {"unsupported_gratka_offer_identity": 1}
    assert parsed.failures == 1
    assert "49066859" in parsed.encountered_identities
    assert "unsupported_gratka_offer_identity" in parsed.failure_contexts[0]


def test_bundled_oi_is_skipped_without_classifying_its_description():
    parsed = _parse(
        house=True, href="/nieruchomosci/dom-krakow/oi/48981285",
        field="propertyCardTitle", value="Pakiet trzech mieszkań - do remontu - Szczawnica",
        description="Pakiet 3 mieszkań bądź zakup pojedynczego mieszkania.",
    )
    assert all(s.listing.source_listing_id != "48981285" for s in parsed.seeds)
    assert parsed.failure_reasons == {"unsupported_gratka_offer_identity": 1}


def test_unsupported_identity_audit_is_separate_from_invalid_urls(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(backfill_audit, "DATABASE_PATH", tmp_path / "absent.db")
    snapshot = tmp_path / "oi.html"
    snapshot.write_text(_html(href="/nieruchomosci/mieszkanie-krakow/oi/49066859"),
                        encoding="utf-8")
    parsed = parse_manual_backfill("gratka", snapshot)
    backfill_cli._print_summary(parsed, None)
    assert backfill_audit.print_parser_audit(parsed) is False
    output = capsys.readouterr().out
    assert "UNSUPPORTED GRATKA /oi/ CARDS: 1" in output
    assert "OTHER INVALID CARDS: 0" in output
    assert "MISSING CANONICAL_URL: 0" in output
    assert "Malformed/incomplete cards skipped: 0" in output
    assert "Unsupported Gratka /oi/ cards skipped: 1" in output


def test_ob_query_fragment_preserve_gmail_compatible_identity():
    parsed = _parse(href="https://gratka.pl/nieruchomosci/mieszkanie-krakow/ob/49177743?x=y#photos")
    listing = parsed.seeds[0].listing
    assert listing.url == "https://gratka.pl/nieruchomosci/mieszkanie-krakow/ob/49177743"
    assert gratka_identity(listing.url) == listing.source_listing_id == "49177743"


@pytest.mark.parametrize("href", [
    "https://gratka.pl.evil.example/nieruchomosci/dom-test/ob/123",
    "https://evilgratka.pl/nieruchomosci/dom-test/ob/123",
    "https://evil.com/nieruchomosci/dom-test/ob/123",
    "https://user:password@gratka.pl/nieruchomosci/dom-test/ob/123",
    "https://gratka.pl:443/nieruchomosci/dom-test/ob/123",
    "javascript:alert(1)", "file:///test", "data:text/html,test",
    "/nieruchomosci/dom-test/ob/not-an-id", "/nieruchomosci/dom-test",
    "/nieruchomosci/dzialka-test/ob/123", "/konto/ob/123",
    "https://link.gratka.pl/click/opaque", "/nieruchomosci/dom-test%2fevil/ob/123",
])
def test_url_security_and_missing_provable_offer_identity(href):
    assert canonical_gratka_url(href) is None
    assert _parse(href=href).failure_reasons == {"missing_canonical_url": 1}


@pytest.mark.parametrize("field,reason", [
    ("propertyCardPrice", "missing_price"), ("cardPropertyInfoArea", "missing_area"),
    ("cardPropertyInfoRooms", "missing_rooms"), ("propertyCardLocation", "missing_location"),
])
def test_bad_card_isolated_and_reported(field, reason):
    parsed = _parse(field=field, value="")
    assert len(parsed.seeds) == 1 and parsed.failure_reasons == {reason: 1}
    assert "card 1 (49177743)" in parsed.failure_contexts[0]


@pytest.mark.parametrize("title,description,parking", [
    ("Mieszkanie", "W pobliżu garaż i parking.", None),
    ("Mieszkanie", "Miejsce parkingowe: tak", True),
    ("Mieszkanie", "Brak przynależnego miejsca parkingowego.", False),
    ("Mieszkanie, garaż", "", None),
])
def test_listing_parking_evidence_only(title, description, parking):
    result = _parse(field="propertyCardTitle", value=title, description=description)
    listing = result.seeds[0].listing
    assert listing.has_parking is parking


@pytest.mark.parametrize("text,condition", [
    ("Nowe mieszkanie, rok budowy: 2026", None),
    ("W stanie deweloperskim", PropertyCondition.DEVELOPER_STANDARD),
    ("Po generalnym remoncie", PropertyCondition.FULLY_RENOVATED),
    ("Gotowe do zamieszkania", PropertyCondition.FULLY_RENOVATED),
    ("Do remontu", PropertyCondition.NEEDS_RENOVATION),
])
def test_shared_condition_classifier(text, condition):
    assert _parse(description=text).seeds[0].listing.condition is condition


def test_title_room_disagreement_is_skipped():
    assert _parse(field="propertyCardTitle", value="76m², 5 pokoi").failure_reasons == {
        "conflicting_rooms": 1
    }


def test_same_identity_changed_price_deduplicates_across_files(tmp_path):
    (tmp_path / "a.html").write_text(_html(), encoding="utf-8")
    (tmp_path / "b.html").write_text(_html(field="propertyCardPrice", value="720 000 zł"),
                                    encoding="utf-8")
    parsed = parse_manual_backfill("gratka", tmp_path, observed_at=OBSERVED_AT)
    assert (parsed.cards_found, len(parsed.seeds), parsed.across_file_duplicates) == (4, 2, 2)
    assert parsed.promoted_cards == 2


def test_promoted_duplicate_within_file_is_one_candidate():
    soup = BeautifulSoup(_html(), "html.parser")
    promoted = soup.select_one('[data-property-id="1542000000"]')
    promoted.insert_after(BeautifulSoup(str(promoted), "html.parser"))
    parsed = GratkaHtmlSnapshotParser().parse_html(str(soup))
    assert (parsed.cards_found, len(parsed.seeds), parsed.duplicates) == (3, 2, 1)


@pytest.mark.parametrize("conflict", [False, True])
def test_mixed_folder_and_type_conflict_flagged_before_dedup(tmp_path, monkeypatch, conflict):
    monkeypatch.setattr(backfill_audit, "DATABASE_PATH", tmp_path / "absent.db")
    (tmp_path / "apartments.html").write_text(_html(), encoding="utf-8")
    house = _html(house=True)
    if not conflict:
        house = house.replace("49177743", "49177744").replace("48998507", "48998508")
    (tmp_path / "houses.html").write_text(house, encoding="utf-8")
    parsed = parse_manual_backfill("gratka", tmp_path)
    assert parsed.failure_reasons.get("identity_type_conflict", 0) == (2 if conflict else 0)
    assert backfill_audit.print_parser_audit(parsed) is conflict
    if not conflict:
        assert len(parsed.seeds) == 4
        assert sum(s.listing.property_type is PropertyType.HOUSE for s in parsed.seeds) == 2


def test_preserve_rich_monitored_row_and_event_free_seed_import(tmp_path, monkeypatch):
    monkeypatch.setattr(TelegramClient, "send_message", lambda *a, **k: pytest.fail("send"))
    engine, repository, service = _service(tmp_path)
    seeds = _parse().seeds
    rich = seeds[0].listing.model_copy(update={
        "price_pln": 720000, "has_parking": True, "has_garden": True,
        "has_balcony": True, "has_terrace": False, "street": "Verified street",
        "construction_year": 2020, "floor": 2, "condition": PropertyCondition.MODERN,
        "title": "Verified title", "district": "Verified district",
    })
    repository.upsert_observation(rich, observed_at=OBSERVED_AT)
    before = repository.get_listing("gratka", rich.source_listing_id).model_dump()
    service.import_seeds(seeds)
    service.import_seeds(seeds)
    assert repository.get_listing("gratka", rich.source_listing_id).model_dump() == before
    with repository.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(PriceHistoryRecord)) == 0
        assert session.scalar(select(func.count()).select_from(NotificationOutboxRecord)) == 0
    engine.dispose()


@pytest.mark.parametrize("stored_id,stored_type,exit_code", [
    ("49177743", "apartment", 0), ("wrong-id", "apartment", 2),
    ("49177743", "house", 2),
])
def test_dry_run_is_read_only_and_blocks_identity_type_mismatches(
    tmp_path, monkeypatch, capsys, stored_id, stored_type, exit_code,
):
    database = tmp_path / "audit.db"
    listing = _parse().seeds[0].listing
    with sqlite3.connect(database) as c:
        c.execute("CREATE TABLE listings(id,source,source_listing_id,url,property_type)")
        c.execute("INSERT INTO listings VALUES(1,?,?,?,?)", (
            "gratka", stored_id, listing.url, stored_type,
        ))
    monkeypatch.setattr(backfill_audit, "DATABASE_PATH", database)
    for name in ("initialize_database", "create_database_engine", "delivery_lock"):
        monkeypatch.setattr(backfill_cli, name, lambda *a, **k: pytest.fail("write path"))
    monkeypatch.setattr(socket, "create_connection", lambda *a, **k: pytest.fail("network"))
    monkeypatch.setattr(TelegramClient, "send_message", lambda *a, **k: pytest.fail("send"))
    before = hashlib.sha256(database.read_bytes()).digest()
    assert backfill_cli.main([
        "--source", "gratka", "--path", str(FIXTURE), "--dry-run",
    ]) == exit_code
    assert hashlib.sha256(database.read_bytes()).digest() == before
    output = capsys.readouterr().out
    assert "EXPLICIT GRATKA IDS (unique): 2" in output
    if exit_code:
        assert "STOP:" in output
