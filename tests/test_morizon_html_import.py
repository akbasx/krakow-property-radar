"""Local Morizon cards preserve identity and cannot trigger production writes/sends."""

import hashlib
import socket
import sqlite3
from pathlib import Path

import pytest
from bs4 import BeautifulSoup
from sqlalchemy import func, select

from app.inventory import backfill_audit, backfill_cli
from app.inventory.backfill import parse_manual_backfill
from app.inventory.morizon_html import (
    MorizonHtmlSnapshotParser,
    canonical_morizon_url,
    morizon_identity,
)
from app.models.property_listing import PropertyCondition, PropertyType
from tests.test_manual_inventory_backfill import OBSERVED_AT, _service

FIXTURE = Path(__file__).parent / "fixtures/morizon_search_results.html"


def _html(field=None, value=None, *, description=None, href=None):
    soup = BeautifulSoup(FIXTURE.read_text(encoding="utf-8"), "html.parser")
    card = soup.select_one('a.property-card[data-cy="propertyUrl"]')
    if field:
        card.select_one(f'[data-cy="{field}"]').string = value
    if description is not None:
        node = soup.new_tag("div", attrs={"class": "description__content"})
        node.string = description
        card.append(node)
    if href is not None:
        card["href"] = href
    return str(soup)


def _parse(html=None):
    return MorizonHtmlSnapshotParser().parse_html(
        html or FIXTURE.read_text(encoding="utf-8"), observed_at=OBSERVED_AT
    )


def test_normal_promoted_cards_and_scoped_boundary():
    result = _parse()
    assert (result.cards_found, len(result.seeds), result.failures) == (2, 2, 0)
    first, promoted = [seed.listing for seed in result.seeds]
    assert first.source == "morizon"
    assert first.source_listing_id == "mzn2048000001"  # Not data-property-id=999001.
    assert first.url.endswith("-mzn2048000001") and "?" not in first.url
    assert (first.price_pln, first.area_m2, first.rooms) == (855900, 63.15, 4)
    assert (first.city, first.district) == ("Kraków", "Podgórze")
    assert first.property_type is PropertyType.APARTMENT
    assert (first.floor, first.total_floors) == (0, 4)
    assert first.price_per_m2_pln == pytest.approx(855900 / 63.15)
    assert first.has_parking is first.has_garden is first.has_balcony is None
    assert first.has_terrace is first.construction_year is first.condition is None
    assert promoted.source_listing_id == "mzn2048000002"
    assert (promoted.floor, promoted.total_floors, promoted.construction_year) == (2, 4, 2026)
    assert promoted.condition is PropertyCondition.DEVELOPER_STANDARD
    assert promoted.has_parking is True
    assert promoted.has_garden is promoted.has_balcony is promoted.has_terrace is True
    assert all(seed.preserve_existing for seed in result.seeds)


@pytest.mark.parametrize("href", [
    "https://morizon.pl.evil.example/oferta/sprzedaz-mieszkanie-test-mzn1",
    "https://evilmorizon.pl/oferta/sprzedaz-mieszkanie-test-mzn1",
    "https://user:secret@www.morizon.pl/oferta/sprzedaz-mieszkanie-test-mzn1",
    "https://www.morizon.pl:444/oferta/sprzedaz-mieszkanie-test-mzn1",
    "javascript:alert(1)", "data:text/plain,test", "file:///test",
    "https://www.morizon.pl/account", "/oferta/sprzedaz-dzialka-test-mzn1",
    "https://www.morizon.pl/oferta/sprzedaz-mieszkanie-test%2fmzn1",
])
def test_untrusted_or_non_apartment_destinations_rejected(href):
    assert canonical_morizon_url(href) is None
    result = _parse(_html(href=href))
    assert result.failures == 1
    assert result.failure_reasons == {"missing_canonical_url": 1}


def test_canonical_identity_ignores_price_title_and_tracking():
    first = _parse().seeds[0].listing
    changed = _parse(_html("propertyCardPrice", "820 000 zł")).seeds[0].listing
    assert first.source_listing_id == changed.source_listing_id
    path = "/oferta/sprzedaz-mieszkanie-krakow-without-token"
    fallback = _parse(_html(href=path + "?tracking=x#images")).seeds[0].listing
    other = _parse(_html("propertyCardTitle", "Different title", href=path)).seeds[0].listing
    assert fallback.source_listing_id.startswith("url-")
    assert fallback.source_listing_id == other.source_listing_id
    assert morizon_identity(first.url) == "mzn2048000001"


@pytest.mark.parametrize("field,value,reason", [
    ("propertyCardPrice", "Zapytaj o cenę", "missing_price"),
    ("cardPropertyInfoArea", "-", "missing_area"),
    ("cardPropertyInfoRooms", "-", "missing_rooms"),
    ("propertyCardLocation", "", "missing_location"),
    ("propertyCardTitle", "", "missing_title"),
])
def test_incomplete_card_skipped_with_context(field, value, reason):
    result = _parse(_html(field, value))
    assert len(result.seeds) == 1 and result.failures == 1
    assert result.failure_reasons == {reason: 1}
    assert result.failure_contexts == (f"card 1: {reason}",)


def test_explicit_contradictory_rooms_skipped():
    assert _parse(_html(description="Liczba pokoi: 5")).failure_reasons == {
        "conflicting_rooms": 1
    }
    assert _parse(_html("cardPropertyInfoRooms", "1 pokój")).seeds[0].listing.rooms == 1


@pytest.mark.parametrize("text,expected", [("piętro 3", 3), ("parter", 0)])
def test_floor_without_total_is_explicit_not_unknown(text, expected):
    listing = _parse(_html("cardPropertyInfoFloor", text)).seeds[0].listing
    assert listing.floor == expected and listing.total_floors is None


def test_gmail_and_snapshot_resolve_same_source_identity():
    from app.gmail.parsers.morizon import MorizonEmailParser
    from tests.test_portal_email_parsers import email, portal_card

    snapshot = _parse().seeds[0].listing
    message = email(sender="powiadomienia@morizon.pl", subject="Odkryj ofertę", html=portal_card(
        snapshot.url, title="Mieszkanie Kraków", location="Kraków, Podgórze",
        price="855 900 zł", details="63,15 m² 4 pokoje",
    ))
    parsed = MorizonEmailParser().parse(message)
    assert len(parsed) == 1
    assert (parsed[0].source, parsed[0].source_listing_id) == (
        snapshot.source, snapshot.source_listing_id,
    )


@pytest.mark.parametrize("description,parking", [
    ("W pobliżu parking i garaż, miejsce postojowe do wynajęcia.", None),
    ("Miejsce parkingowe: tak", True),
    ("Do mieszkania przynależy miejsce postojowe.", True),
    ("Brak przynależnego miejsca parkingowego.", False),
    ("Miejsce parkingowe: nie", False),
])
def test_parking_requires_listing_specific_evidence(description, parking):
    assert _parse(_html(description=description)).seeds[0].listing.has_parking is parking


@pytest.mark.parametrize("description,condition", [
    ("Nowe mieszkanie, rok budowy 2026.", None),
    ("W stanie deweloperskim.", PropertyCondition.DEVELOPER_STANDARD),
    ("Mieszkanie po generalnym remoncie.", PropertyCondition.FULLY_RENOVATED),
    ("Mieszkanie do remontu.", PropertyCondition.NEEDS_RENOVATION),
])
def test_shared_condition_semantics(description, condition):
    assert _parse(_html(description=description)).seeds[0].listing.condition is condition


def test_multiple_pages_promoted_repeats_and_changed_price_deduplicate(tmp_path):
    (tmp_path / "first.html").write_text(_html(), encoding="utf-8")
    (tmp_path / "second.html").write_text(
        _html("propertyCardPrice", "820 000 zł"), encoding="utf-8"
    )
    parsed = parse_manual_backfill("morizon", tmp_path, observed_at=OBSERVED_AT)
    assert (parsed.cards_found, len(parsed.seeds), parsed.across_file_duplicates) == (4, 2, 2)
    assert len(parsed.encountered_identities) == 4


def test_repeated_promoted_card_within_page_is_one_seed():
    soup = BeautifulSoup(_html(), "html.parser")
    promoted = soup.select('[data-property-id="999002"]')[0]
    promoted.insert_after(BeautifulSoup(str(promoted), "html.parser"))
    parsed = _parse(str(soup))
    assert (parsed.cards_found, len(parsed.seeds), parsed.duplicates) == (3, 2, 1)


def test_two_result_sections_are_ambiguous_not_combined():
    with pytest.raises(ValueError, match="ambiguous"):
        _parse(_html() + _html())


def test_unrecognized_page_is_a_file_failure_not_silent_empty_success(tmp_path):
    (tmp_path / "broken.html").write_text("<html>not search results</html>", encoding="utf-8")
    parsed = parse_manual_backfill("morizon", tmp_path)
    assert parsed.files_failed == 1
    assert "broken.html" in parsed.failure_contexts[0]


def test_seed_path_preserves_rich_monitored_rows_and_is_event_free(tmp_path, monkeypatch):
    from app.database.models import ListingRecord, NotificationOutboxRecord, PriceHistoryRecord
    from app.telegram.client import TelegramClient

    monkeypatch.setattr(TelegramClient, "send_message", lambda *a, **k: pytest.fail("send"))
    engine, repository, service = _service(tmp_path)
    seeds = _parse().seeds
    rich = seeds[0].listing.model_copy(update={
        "price_pln": 830000, "title": "Verified title", "street": "ul. Verified",
        "floor": 3, "construction_year": 2020, "has_parking": True,
        "has_garden": False, "has_balcony": True, "has_terrace": False,
        "condition": PropertyCondition.MODERN,
    })
    repository.upsert_observation(rich, observed_at=OBSERVED_AT)
    before = repository.get_listing("morizon", rich.source_listing_id).model_dump()
    first = service.import_seeds(seeds)
    second = service.import_seeds(seeds)
    assert (first.created, first.updated, second.created, second.updated) == (1, 1, 0, 2)
    after = repository.get_listing("morizon", rich.source_listing_id).model_dump()
    assert before == after
    with repository.session_factory() as session:
        rows = list(session.scalars(select(ListingRecord)))
        assert {r.inventory_origin for r in rows} == {"MONITORED", "SEEDED"}
        assert session.scalar(select(func.count()).select_from(PriceHistoryRecord)) == 0
        assert session.scalar(select(func.count()).select_from(NotificationOutboxRecord)) == 0
    engine.dispose()


def test_dry_run_read_only_db_comparison_and_no_write_initialization(tmp_path, monkeypatch, capsys):
    database = tmp_path / "audit.db"
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE listings(id,source,source_listing_id,url)")
        connection.execute("INSERT INTO listings VALUES(1,?,?,?)", (
            "morizon", "mzn2048000001", _parse().seeds[0].listing.url,
        ))
    monkeypatch.setattr(backfill_audit, "DATABASE_PATH", database)
    for name in ("initialize_database", "create_database_engine", "delivery_lock"):
        monkeypatch.setattr(backfill_cli, name, lambda *a, **k: pytest.fail("write path"))
    monkeypatch.setattr(socket, "create_connection", lambda *a, **k: pytest.fail("network"))
    before = hashlib.sha256(database.read_bytes()).digest()
    assert backfill_cli.main(["--source", "morizon", "--path", str(FIXTURE), "--dry-run"]) == 0
    assert hashlib.sha256(database.read_bytes()).digest() == before
    output = capsys.readouterr().out
    assert "EXISTING DB IDENTITIES: 1" in output
    assert "NEW IDENTITIES: 1" in output
    assert "IDENTITY MISMATCHES: 0" in output


def test_identity_mismatch_stops_dry_run(tmp_path, monkeypatch, capsys):
    database = tmp_path / "audit.db"
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE listings(id,source,source_listing_id,url)")
        connection.execute("INSERT INTO listings VALUES(1,?,?,?)", (
            "morizon", "wrong-email-identity", _parse().seeds[0].listing.url,
        ))
    monkeypatch.setattr(backfill_audit, "DATABASE_PATH", database)
    assert backfill_cli.main(["--source", "morizon", "--path", str(FIXTURE), "--dry-run"]) == 2
    assert "STOP: DB1" in capsys.readouterr().out


@pytest.mark.parametrize("target,mismatches", [(1, 0), (2, 1)])
def test_existing_alias_only_resolves_mismatch_for_same_record(tmp_path, monkeypatch,
                                                             target, mismatches):
    database = tmp_path / "audit.db"
    listing = _parse().seeds[0].listing
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE listings(id,source,source_listing_id,url)")
        connection.execute(
            "CREATE TABLE listing_identity_aliases(source,alias_listing_id,listing_id)"
        )
        connection.execute("INSERT INTO listings VALUES(1,?,?,?)", (
            "morizon", "legacy-identity", listing.url,
        ))
        connection.execute("INSERT INTO listing_identity_aliases VALUES(?,?,?)", (
            "morizon", listing.source_listing_id, target,
        ))
    monkeypatch.setattr(backfill_audit, "DATABASE_PATH", database)
    matches, errors = backfill_audit._compare_existing([listing])
    assert matches == 1 and len(errors) == mismatches
