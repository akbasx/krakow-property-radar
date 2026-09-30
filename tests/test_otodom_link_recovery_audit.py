"""Regression tests for the Gmail-only Otodom historical link audit."""

import base64
import importlib.util
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from app.database import create_database_engine
from app.gmail.normalizer import normalize_gmail_message
from app.gmail.parsers import OtodomEmailParser
from app.monitoring.otodom_link_recovery_audit import (
    ListingEvidence,
    _canonical_urls_from_email,
    audit_records,
    read_only_database_url,
)

_FIXTURE_SPEC = importlib.util.spec_from_file_location(
    "otodom_parser_fixtures", Path(__file__).with_name("test_otodom_parser.py")
)
_FIXTURE_MODULE = importlib.util.module_from_spec(_FIXTURE_SPEC)
_FIXTURE_SPEC.loader.exec_module(_FIXTURE_MODULE)
APARTMENT_SUBJECT = _FIXTURE_MODULE.APARTMENT_SUBJECT
alert_email = _FIXTURE_MODULE.alert_email
listing_card = _FIXTURE_MODULE.listing_card

CANONICAL = "https://www.otodom.pl/pl/oferta/testowe-mieszkanie-IDabc123"
TRACKER = "https://clicks.alerts.otodom.pl/f/a/opaque"


def _record() -> ListingEvidence:
    now = datetime(2026, 1, 2, tzinfo=UTC)
    listing = OtodomEmailParser().parse(alert_email(listing_card(url=TRACKER)))[0]
    return ListingEvidence(17, listing.source_listing_id, TRACKER, listing.title, now, now)


def _gmail_message(html: str, message_id: str = "gmail-1") -> dict:
    body = base64.urlsafe_b64encode(html.encode()).decode().rstrip("=")
    return {
        "id": message_id,
        "threadId": "thread-1",
        "internalDate": "1767312000000",
        "payload": {
            "mimeType": "text/html",
            "headers": [
                {"name": "From", "value": "Otodom <zapisane-wyszukiwania@alerts.otodom.pl>"},
                {"name": "Subject", "value": APARTMENT_SUBJECT},
            ],
            "body": {"data": body},
        },
    }


def _card(extra: str = "") -> str:
    return listing_card(url=TRACKER).replace("</div>", f"{extra}</div>")


class _FakeGmail:
    def __init__(self, messages: dict[str, dict], result_ids: list[str] | None = None):
        self.messages = messages
        self.result_ids = list(messages) if result_ids is None else result_ids
        self.queries = []
        self.fetched = []

    def search_message_ids(self, query: str, max_results: int = 20) -> list[str]:
        self.queries.append(query)
        return self.result_ids[:max_results]

    def fetch_message(self, message_id: str) -> dict:
        self.fetched.append(message_id)
        return self.messages[message_id]


def test_candidate_scan_handles_plain_encoded_and_html_escaped_offer_urls():
    encoded = "href%3D%22https%3A%2F%2Fwww.otodom.pl%2Fpl%2Foferta%2Fencoded-IDxyz789%22"
    body = (
        f'<a href="https://www.otodom.pl/pl/konto">account</a>'
        f'<a href="{CANONICAL}?utm_source=x&amp;ref=a#top">offer</a> '
        f"{encoded} plain-text:{CANONICAL}"
    )
    assert _canonical_urls_from_email(body) == [
        "https://www.otodom.pl/pl/oferta/encoded-IDxyz789", CANONICAL
    ]


def test_external_deceptive_unsafe_scheme_and_non_offer_targets_are_rejected():
    body = " ".join([
        "https://evil.example/pl/oferta/x-IDabc123",
        "https://otodom.pl.evil.com/pl/oferta/x-IDabc123",
        "https://tracker.invalid/?target=https://www.otodom.pl/pl/oferta/x-IDabc123",
        "javascript:https://www.otodom.pl/pl/oferta/x-IDabc123",
        "data:text/html,https://www.otodom.pl/pl/oferta/x-IDabc123",
        "https://www.otodom.pl/pl/miasto/krakow",
    ])
    assert _canonical_urls_from_email(body) == []


def test_audit_recovers_canonical_offer_elsewhere_in_matching_alert():
    raw = _gmail_message(_card(f"<script>offer='{CANONICAL}'</script>"))
    parsed = OtodomEmailParser().parse(normalize_gmail_message(raw))
    assert parsed and parsed[0].source_listing_id == _record().source_listing_id
    gmail = _FakeGmail({"gmail-1": raw})
    results, read = audit_records([_record()], gmail)
    assert read == 1
    assert results[0].status == "RECOVERABLE"
    assert results[0].canonical_url == CANONICAL
    assert gmail.fetched == ["gmail-1"]


def test_multiple_offer_urls_without_identity_match_are_ambiguous():
    html = _card(f"{CANONICAL} https://www.otodom.pl/pl/oferta/other-IDdef456")
    results, _ = audit_records([_record()], _FakeGmail({"gmail-1": _gmail_message(html)}))
    assert results[0].status == "AMBIGUOUS"
    assert results[0].canonical_url is None


def test_multiple_offer_urls_use_exact_source_listing_id_match():
    record = _record()
    record = ListingEvidence(
        record.id, "IDabc123", record.url, record.title, record.first_seen_at, record.last_seen_at
    )
    html = _card(f"{CANONICAL} https://www.otodom.pl/pl/oferta/other-IDdef456")
    results, _ = audit_records([record], _FakeGmail({"gmail-1": _gmail_message(html)}))
    assert results[0].status == "RECOVERABLE"
    assert results[0].canonical_url == CANONICAL


def test_missing_message_and_no_canonical_evidence_are_distinct():
    missing, _ = audit_records([_record()], _FakeGmail({}, []))
    no_evidence, _ = audit_records([_record()], _FakeGmail({"gmail-1": _gmail_message(_card())}))
    assert missing[0].status == "MESSAGE_NOT_FOUND"
    assert no_evidence[0].status == "NO_CANONICAL_EVIDENCE"


def test_audit_does_not_follow_listing_urls_or_use_non_gmail_transport():
    raw = _gmail_message(_card(CANONICAL))
    gmail = _FakeGmail({"gmail-1": raw})
    results, _ = audit_records([_record()], gmail)
    assert results[0].canonical_url == CANONICAL
    assert gmail.fetched == ["gmail-1"]
    assert gmail.queries[0].startswith("in:anywhere from:zapisane-wyszukiwania@alerts.otodom.pl")


def test_database_connection_mode_used_by_audit_rejects_writes(tmp_path):
    path = tmp_path / "audit.db"
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE probe (value INTEGER)")
    engine = create_database_engine(read_only_database_url(path))
    try:
        with engine.begin() as connection:
            try:
                connection.exec_driver_sql("INSERT INTO probe VALUES (1)")
            except Exception:
                pass
            else:
                raise AssertionError("audit SQLite URL unexpectedly permitted a write")
    finally:
        engine.dispose()
