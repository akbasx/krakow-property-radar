"""House support reuses the local adapter without changing apartment or event semantics."""

import hashlib
import socket
import sqlite3
from pathlib import Path

import pytest
from bs4 import BeautifulSoup
from sqlalchemy import func, select

from app.database.models import NotificationOutboxRecord, PriceHistoryRecord
from app.inventory import backfill_audit, backfill_cli
from app.inventory.backfill import parse_manual_backfill
from app.inventory.morizon_html import MorizonHtmlSnapshotParser, canonical_morizon_url
from app.models.property_listing import PropertyCondition, PropertyType
from app.telegram.client import TelegramClient
from tests.test_manual_inventory_backfill import OBSERVED_AT, _service
from tests.test_morizon_html_import import FIXTURE as APARTMENTS

FIXTURE = Path(__file__).parent / "fixtures/morizon_house_search_results.html"


def _html(field=None, text=None, description=None):
    soup = BeautifulSoup(FIXTURE.read_text(encoding="utf-8"), "html.parser")
    card = soup.select_one('a.property-card[data-cy="propertyUrl"]')
    if field:
        card.select_one(f'[data-cy="{field}"]').string = text
    if description is not None:
        node = soup.new_tag("div", attrs={"class": "description__content"})
        node.string = description
        card.append(node)
    return str(soup)


def _parse(html=None):
    return MorizonHtmlSnapshotParser().parse_html(html or _html(), observed_at=OBSERVED_AT)


def test_normal_promoted_house_cards_and_optional_unknowns():
    parsed = _parse()
    assert (parsed.cards_found, len(parsed.seeds), parsed.failures) == (2, 2, 0)
    first, second = [seed.listing for seed in parsed.seeds]
    assert all(seed.listing.property_type is PropertyType.HOUSE for seed in parsed.seeds)
    assert first.source_listing_id == "mzn2048119355" and first.source == "morizon"
    assert (first.price_pln, first.area_m2, first.rooms) == (890000, 102, 6)
    assert (first.city, first.district) == ("Kraków", "Zwierzyniec")
    assert "?" not in first.url and "#" not in first.url
    assert first.floor is first.total_floors is first.construction_year is None
    assert first.has_parking is first.has_garden is first.has_terrace is first.has_balcony is None
    assert first.condition is None
    assert second.condition is PropertyCondition.DEVELOPER_STANDARD
    assert all(seed.preserve_existing for seed in parsed.seeds)


def test_url_type_not_title_words_and_gmail_identity_agree():
    from app.gmail.parsers.morizon import MorizonEmailParser
    from tests.test_portal_email_parsers import email, portal_card

    house = _parse(_html("propertyCardTitle", "Nowoczesne mieszkanie")).seeds[0].listing
    assert house.property_type is PropertyType.HOUSE
    message = email(sender="powiadomienia@morizon.pl", subject="Odkryj ofertę", html=portal_card(
        house.url, title="Dom Kraków", location="Kraków, Zwierzyniec",
        price="890 000 zł", details="102 m² 6 pokoi",
    ))
    gmail = MorizonEmailParser().parse(message)[0]
    assert (gmail.source_listing_id, gmail.property_type) == (
        house.source_listing_id, house.property_type,
    )


@pytest.mark.parametrize("href", [
    "https://morizon.pl.evil.example/oferta/sprzedaz-dom-test-mzn1",
    "https://x@www.morizon.pl/oferta/sprzedaz-dom-test-mzn1",
    "https://www.morizon.pl:443/oferta/sprzedaz-dom-test-mzn1",
    "javascript:alert(1)", "/oferta/wynajem-dom-test-mzn1", "/oferta/sprzedaz-dzialka-mzn1",
])
def test_house_url_security_not_loosened(href):
    assert canonical_morizon_url(href) is None


@pytest.mark.parametrize("field", ["propertyCardPrice", "cardPropertyInfoArea",
                                   "cardPropertyInfoRooms", "propertyCardLocation"])
def test_incomplete_house_is_skipped(field):
    parsed = _parse(_html(field, ""))
    assert parsed.failures == 1 and len(parsed.seeds) == 1


@pytest.mark.parametrize("title,description,parking", [
    ("Dom z garażem", "", True), ("Dom, garaż w cenie", "", True),
    ("Dom - garaż", "W pobliżu parking i garaż do wynajęcia.", None),
    ("Dom", "Miejsce parkingowe: tak", True),
    ("Dom z garażem", "Brak miejsca parkingowego", None),
    ("Dom", "Parking: -", None),
])
def test_house_parking_is_card_specific(title, description, parking):
    listing = _parse(_html("propertyCardTitle", title, description)).seeds[0].listing
    assert listing.has_parking is parking


@pytest.mark.parametrize("text,condition", [
    ("Nowy dom, rok budowy: 2026", None),
    ("W stanie deweloperskim", PropertyCondition.DEVELOPER_STANDARD),
    ("Mieszkanie po generalnym remoncie", PropertyCondition.FULLY_RENOVATED),
    ("Do remontu", PropertyCondition.NEEDS_RENOVATION),
])
def test_house_shared_condition_semantics(text, condition):
    assert _parse(_html(description=text)).seeds[0].listing.condition is condition


@pytest.mark.parametrize("description", [
    "102 m² powierzchni całkowitej oraz około 80 m² powierzchni użytkowej.",
    "Pow. użytkowa domu ok. 78m2.",
])
def test_conflicting_house_usable_area_is_not_silently_accepted(description):
    parsed = _parse(_html(description=description))
    assert parsed.failure_reasons == {"conflicting_usable_area": 1}
    assert len(parsed.seeds) == 1


def test_matching_house_usable_area_and_plot_area_are_not_conflicts():
    parsed = _parse(_html(description="Powierzchnia użytkowa domu wynosi 102 m2. Działka 550 m²."))
    assert parsed.failures == 0 and parsed.seeds[0].listing.area_m2 == 102


def test_mixed_folder_and_house_price_change_deduplicate(tmp_path):
    (tmp_path / "apartments.html").write_bytes(APARTMENTS.read_bytes())
    (tmp_path / "houses.html").write_text(_html(), encoding="utf-8")
    (tmp_path / "houses_again.html").write_text(
        _html("propertyCardPrice", "870 000 zł"), encoding="utf-8",
    )
    parsed = parse_manual_backfill("morizon", tmp_path, observed_at=OBSERVED_AT)
    assert (parsed.cards_found, len(parsed.seeds), parsed.duplicates) == (6, 4, 2)
    assert [s.listing.property_type for s in parsed.seeds].count(PropertyType.HOUSE) == 2
    assert [s.listing.property_type for s in parsed.seeds].count(PropertyType.APARTMENT) == 2


@pytest.mark.parametrize("same_file", [True, False])
def test_snapshot_identity_type_conflict_is_flagged_before_deduplication(
    tmp_path, monkeypatch, same_file,
):
    monkeypatch.setattr(backfill_audit, "DATABASE_PATH", tmp_path / "absent.db")
    house_html = _html()
    apartment_html = house_html.replace("sprzedaz-dom-", "sprzedaz-mieszkanie-")
    if same_file:
        soup = BeautifulSoup(house_html, "html.parser")
        other = BeautifulSoup(apartment_html, "html.parser")
        soup.select_one("section").append(other.select_one('[data-property-id="999100"]'))
        (tmp_path / "mixed.html").write_text(str(soup), encoding="utf-8")
    else:
        (tmp_path / "house.html").write_text(house_html, encoding="utf-8")
        (tmp_path / "apartment.html").write_text(apartment_html, encoding="utf-8")
    parsed = parse_manual_backfill("morizon", tmp_path)
    assert parsed.failure_reasons["identity_type_conflict"] >= 1
    assert backfill_audit.print_parser_audit(parsed) is True


def test_house_without_pagination_requires_reliable_page_context():
    with pytest.raises(ValueError):
        _parse(_html().replace('/domy/', '/konto/'))


def test_rich_monitored_house_preserved_no_events_outbox_or_telegram(tmp_path, monkeypatch):
    monkeypatch.setattr(TelegramClient, "send_message", lambda *a, **k: pytest.fail("send"))
    engine, repository, service = _service(tmp_path)
    seeds = _parse().seeds
    rich = seeds[0].listing.model_copy(update={
        "price_pln": 880000, "has_parking": True, "has_garden": True,
        "has_balcony": True, "has_terrace": False, "street": "Verified street",
        "construction_year": 2020, "condition": PropertyCondition.MODERN,
    })
    repository.upsert_observation(rich, observed_at=OBSERVED_AT)
    before = repository.get_listing("morizon", rich.source_listing_id).model_dump()
    service.import_seeds(seeds)
    assert repository.get_listing("morizon", rich.source_listing_id).model_dump() == before
    with repository.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(PriceHistoryRecord)) == 0
        assert session.scalar(select(func.count()).select_from(NotificationOutboxRecord)) == 0
    engine.dispose()


@pytest.mark.parametrize("stored_type,exit_code", [("house", 0), ("apartment", 2)])
def test_house_dry_run_is_read_only_and_flags_cross_type_conflict(
    tmp_path, monkeypatch, capsys, stored_type, exit_code,
):
    database = tmp_path / "audit.db"
    house = _parse().seeds[0].listing
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE listings(id,source,source_listing_id,url,property_type)")
        connection.execute("INSERT INTO listings VALUES(1,?,?,?,?)", (
            "morizon", house.source_listing_id, house.url, stored_type,
        ))
    monkeypatch.setattr(backfill_audit, "DATABASE_PATH", database)
    for name in ("create_database_engine", "initialize_database", "delivery_lock"):
        monkeypatch.setattr(backfill_cli, name, lambda *a, **k: pytest.fail("write path"))
    monkeypatch.setattr(socket, "create_connection", lambda *a, **k: pytest.fail("network"))
    monkeypatch.setattr(TelegramClient, "send_message", lambda *a, **k: pytest.fail("send"))
    before = hashlib.sha256(database.read_bytes()).digest()
    assert backfill_cli.main([
        "--source", "morizon", "--path", str(FIXTURE), "--dry-run",
    ]) == exit_code
    assert hashlib.sha256(database.read_bytes()).digest() == before
    assert f"CROSS-TYPE CONFLICTS: {int(exit_code == 2)}" in capsys.readouterr().out
