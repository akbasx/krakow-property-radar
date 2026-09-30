"""Security-focused local Telegram listing-link tests."""

import socket
from pathlib import Path
from urllib.parse import quote

import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.database import ListingRepository, create_database_engine, initialize_database
from app.database.conversion import record_to_listing
from app.database.models import ListingRecord
from app.events import detect_listing_event
from app.filters import FilterDecision, FilterResult
from app.manual_enrichment import effective_listing
from app.models.property_listing import PropertyListing
from app.monitoring import MonitoringResult
from app.sources import MockSourceAdapter
from app.telegram.formatter import TelegramMessageFormatter
from app.telegram.presentation import (
    canonical_listing_url,
    listing_link,
    resolve_listing_url,
)

CANONICAL = "https://www.otodom.pl/pl/oferta/przykladowe-mieszkanie-IDabc123"
TRACKING = "https://clicks.alerts.otodom.pl/f/a/token"


def _listing(url: str) -> PropertyListing:
    baseline = MockSourceAdapter().fetch_listings()[0]
    return baseline.model_copy(update={"url": url})


def _monitoring_result(listing: PropertyListing) -> MonitoringResult:
    return MonitoringResult(
        listing=listing,
        filter_result=FilterResult(FilterDecision.MATCH, listing, []),
        listing_event=detect_listing_event(listing),
        persistence_skipped=False,
        persistence_skip_reason=None,
    )


def test_canonical_otodom_offer_is_preserved_and_tracking_removed() -> None:
    raw = CANONICAL + "?utm_source=alert#details"

    assert canonical_listing_url(raw) == CANONICAL
    assert f'href="{CANONICAL}"' in listing_link(raw)


@pytest.mark.parametrize("parameter", ["url", "target", "redirect"])
def test_otodom_tracking_query_embedded_offer_recovers(parameter: str) -> None:
    raw = f"{TRACKING}?{parameter}={quote(CANONICAL, safe='')}"

    result = resolve_listing_url(raw)

    assert result.canonical_url == CANONICAL
    assert result.method.startswith(f"embedded_{parameter}:")


def test_percent_encoded_nested_target_is_recovered_within_bound() -> None:
    nested = quote(quote(CANONICAL, safe=""), safe="")
    raw = f"{TRACKING}?target={nested}"

    assert canonical_listing_url(raw) == CANONICAL


def test_excessively_nested_percent_encoding_is_not_decoded_unboundedly() -> None:
    nested = CANONICAL
    for _ in range(8):
        nested = quote(nested, safe="")
    raw = f"{TRACKING}?url={nested}"

    assert canonical_listing_url(raw) is None


def test_html_escaped_query_separator_is_handled_locally() -> None:
    raw = f"{TRACKING}?redirect={CANONICAL}&amp;utm_source=mail"

    assert canonical_listing_url(raw) == CANONICAL


@pytest.mark.parametrize(
    "target",
    [
        "https://example.com/pl/oferta/home-IDabc123",
        "https://otodom.pl.evil.com/pl/oferta/home-IDabc123",
        "javascript:alert(1)",
        "data:text/html,hello",
        "file:///tmp/home-IDabc123",
        "https://user:pass@www.otodom.pl/pl/oferta/home-IDabc123",
        "https://www.otodom.pl:8443/pl/oferta/home-IDabc123",
    ],
)
def test_untrusted_or_non_http_otodom_tracking_targets_are_rejected(target: str) -> None:
    raw = f"{TRACKING}?url={quote(target, safe='')}"

    assert canonical_listing_url(raw) is None
    assert listing_link(raw) == "Listing link unavailable"


@pytest.mark.parametrize(
    "url",
    [
        "javascript:alert(1)",
        "data:text/html,hello",
        "file:///tmp/listing",
        "https://www.otodom.pl/pl/oferta/missing-id",
        "https://www.otodom.pl/pl/oferta/home-IDabc/extra",
        "https://www.otodom.pl.evil.com/pl/oferta/home-IDabc",
    ],
)
def test_invalid_direct_otodom_urls_are_unavailable(url: str) -> None:
    assert canonical_listing_url(url) is None
    assert listing_link(url) == "Listing link unavailable"


def test_opaque_tracking_url_and_id_without_path_do_not_get_guessed() -> None:
    assert canonical_listing_url(TRACKING) is None
    assert canonical_listing_url(
        f"{TRACKING}?utm_source=mail"
    ) is None


@pytest.mark.parametrize(
    "url",
    [
        "https://www.nieruchomosci-online.pl/oferta/mieszkanie-123.html?x=1",
        "https://www.morizon.pl/oferta/123?x=1",
        "https://www.olx.pl/d/oferta/mieszkanie-ID123.html?x=1",
    ],
)
def test_other_portal_links_remain_unchanged(url: str) -> None:
    assert canonical_listing_url(url) == url


def test_formatter_changes_only_link_availability_for_recovered_target(
) -> None:
    tracker_url = f"{TRACKING}?url={quote(CANONICAL, safe='')}"
    formatter = TelegramMessageFormatter()

    message = formatter.format(_monitoring_result(_listing(tracker_url)))
    canonical_message = formatter.format(_monitoring_result(_listing(CANONICAL)))

    assert f'href="{CANONICAL}"' in message
    assert message.replace(CANONICAL, "<canonical-url>") == canonical_message.replace(
        CANONICAL, "<canonical-url>"
    )


def test_local_database_round_trip_keeps_original_url_evidence(
    tmp_path: Path,
) -> None:
    tracker_url = f"{TRACKING}?url={quote(CANONICAL, safe='')}"
    engine = create_database_engine(f"sqlite:///{(tmp_path / 'links.db').as_posix()}")
    try:
        initialize_database(engine)
        repository = ListingRepository(sessionmaker(engine, expire_on_commit=False))
        listing = _listing(tracker_url)
        repository.upsert_observation(listing)

        with repository.session_factory() as session:
            record = session.scalar(
                select(ListingRecord).where(
                    ListingRecord.source == listing.source,
                    ListingRecord.source_listing_id == listing.source_listing_id,
                )
            )
            assert record is not None
            effective = effective_listing(session, record, record_to_listing(record))

        assert effective.url == tracker_url
        rendered = TelegramMessageFormatter().format(_monitoring_result(effective))
        assert f'href="{CANONICAL}"' in rendered
    finally:
        engine.dispose()


def test_link_resolution_does_not_open_network_connections(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_if_connected(*args, **kwargs):
        raise AssertionError("Link resolution must never connect to the network")

    monkeypatch.setattr(socket.socket, "connect", fail_if_connected)

    assert canonical_listing_url(f"{TRACKING}?url={quote(CANONICAL, safe='')}") == CANONICAL

