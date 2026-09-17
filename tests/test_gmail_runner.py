"""Integration tests for the manual Gmail monitoring runner."""

from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import sessionmaker

from app.config_loader import load_search_profile
from app.database import ListingRepository, create_database_engine, initialize_database
from app.events import ListingEventType
from app.filters import FilterDecision, HardFilterEngine
from app.gmail import GmailEmailIngestionProvider, ParsedEmailResult
from app.gmail.parsers import OtodomEmailParser
from app.models.property_listing import PropertyListing
from app.monitoring.gmail_runner import parse_runner_arguments, run_gmail_batch
from app.sources import MockSourceAdapter
from app.telegram import TelegramNotificationService

PROJECT_ROOT = Path(__file__).resolve().parents[1]


@dataclass
class FakeBatchProvider:
    results: list[ParsedEmailResult]

    def fetch_email_results(self) -> list[ParsedEmailResult]:
        return self.results


@dataclass
class FakeTelegramSender:
    messages: list[str] = field(default_factory=list)

    def send_message(self, text: str) -> None:
        self.messages.append(text)


@pytest.fixture
def listing_factory() -> Callable[..., PropertyListing]:
    baseline = MockSourceAdapter().fetch_listings()[0]

    def create(**changes: Any) -> PropertyListing:
        data = baseline.model_dump(exclude={"price_per_m2_pln"})
        data.update(changes)
        return PropertyListing.model_validate(data)

    return create


@pytest.fixture
def filter_engine() -> HardFilterEngine:
    profile = load_search_profile(PROJECT_ROOT / "config" / "search_profile.yaml")
    return HardFilterEngine(profile)


@pytest.fixture
def repository(tmp_path: Path) -> Iterator[tuple[Engine, ListingRepository]]:
    engine = create_database_engine(f"sqlite:///{tmp_path / 'runner.db'}")
    initialize_database(engine)
    yield engine, ListingRepository(sessionmaker(engine, expire_on_commit=False))
    engine.dispose()


def parsed_result(*listings: PropertyListing) -> ParsedEmailResult:
    return ParsedEmailResult(
        message_id="gmail-1",
        parser_name="OtodomEmailParser",
        listings=list(listings),
    )


def test_new_match_and_review_notify(
    repository: tuple[Engine, ListingRepository],
    filter_engine: HardFilterEngine,
    listing_factory: Callable[..., PropertyListing],
) -> None:
    _, listing_repository = repository
    sender = FakeTelegramSender()
    notification_service = TelegramNotificationService(sender)
    match = listing_factory(source_listing_id="match", has_parking=True)
    review = listing_factory(source_listing_id="review", has_parking=None)

    summary = run_gmail_batch(
        FakeBatchProvider([parsed_result(match, review)]),  # type: ignore[arg-type]
        filter_engine,
        listing_repository,
        notification_service,
        dry_run=False,
    )

    assert summary.event_counts[ListingEventType.NEW] == 2
    assert summary.filter_counts[FilterDecision.MATCH] == 1
    assert summary.filter_counts[FilterDecision.REVIEW] == 1
    assert summary.telegram_sent == 2
    assert len(sender.messages) == 2


def test_runner_counts_shortlist_tiers(
    repository: tuple[Engine, ListingRepository],
    filter_engine: HardFilterEngine,
    listing_factory: Callable[..., PropertyListing],
) -> None:
    _, listing_repository = repository
    high = listing_factory(
        source_listing_id="high",
        price_pln=550_000,
        area_m2=95.0,
        district="Dębniki",
        construction_year=2022,
        condition="modern",
        has_garden=True,
        has_terrace=True,
    )
    summary = run_gmail_batch(
        FakeBatchProvider([parsed_result(high)]),  # type: ignore[arg-type]
        filter_engine,
        listing_repository,
        TelegramNotificationService(FakeTelegramSender()),
        dry_run=False,
    )
    assert summary.shortlisted == 1
    assert summary.highly_recommended == 1
    assert summary.worth_reviewing == 0


def test_repeated_listing_is_unchanged_without_duplicate_send(
    repository: tuple[Engine, ListingRepository],
    filter_engine: HardFilterEngine,
    listing_factory: Callable[..., PropertyListing],
) -> None:
    _, listing_repository = repository
    sender = FakeTelegramSender()
    notifications = TelegramNotificationService(sender)
    listing = listing_factory(source_listing_id="repeat", has_parking=None)
    provider = FakeBatchProvider([parsed_result(listing)])

    run_gmail_batch(
        provider,  # type: ignore[arg-type]
        filter_engine,
        listing_repository,
        notifications,
        dry_run=False,
    )
    second = run_gmail_batch(
        provider,  # type: ignore[arg-type]
        filter_engine,
        listing_repository,
        notifications,
        dry_run=False,
    )

    assert second.event_counts[ListingEventType.UNCHANGED] == 1
    assert second.telegram_sent == 0
    assert second.telegram_skipped == 1
    assert len(sender.messages) == 1


def test_price_drop_review_notifies_but_increase_skips(
    repository: tuple[Engine, ListingRepository],
    filter_engine: HardFilterEngine,
    listing_factory: Callable[..., PropertyListing],
) -> None:
    _, listing_repository = repository
    sender = FakeTelegramSender()
    notifications = TelegramNotificationService(sender)
    original = listing_factory(
        source_listing_id="price-change", price_pln=850_000, has_parking=None
    )
    lower = listing_factory(
        source_listing_id="price-change", price_pln=800_000, has_parking=None
    )
    higher = listing_factory(
        source_listing_id="price-change", price_pln=825_000, has_parking=None
    )

    run_gmail_batch(
        FakeBatchProvider([parsed_result(original)]),  # type: ignore[arg-type]
        filter_engine,
        listing_repository,
        notifications,
        dry_run=False,
    )
    drop = run_gmail_batch(
        FakeBatchProvider([parsed_result(lower)]),  # type: ignore[arg-type]
        filter_engine,
        listing_repository,
        notifications,
        dry_run=False,
    )
    increase = run_gmail_batch(
        FakeBatchProvider([parsed_result(higher)]),  # type: ignore[arg-type]
        filter_engine,
        listing_repository,
        notifications,
        dry_run=False,
    )

    assert drop.event_counts[ListingEventType.PRICE_DROP] == 1
    assert drop.telegram_sent == 1
    assert increase.event_counts[ListingEventType.PRICE_INCREASE] == 1
    assert increase.telegram_sent == 0
    assert increase.telegram_skipped == 1


def test_rejected_listing_is_not_persisted_or_notified(
    repository: tuple[Engine, ListingRepository],
    filter_engine: HardFilterEngine,
    listing_factory: Callable[..., PropertyListing],
) -> None:
    _, listing_repository = repository
    sender = FakeTelegramSender()
    listing = listing_factory(source_listing_id="reject", price_pln=900_001)

    summary = run_gmail_batch(
        FakeBatchProvider([parsed_result(listing)]),  # type: ignore[arg-type]
        filter_engine,
        listing_repository,
        TelegramNotificationService(sender),
        dry_run=False,
    )

    assert summary.filter_counts[FilterDecision.REJECT] == 1
    assert summary.telegram_sent == 0
    assert sender.messages == []
    assert listing_repository.get_listing(listing.source, listing.source_listing_id) is None


def test_multiple_listings_and_prior_message_error_are_isolated(
    repository: tuple[Engine, ListingRepository],
    filter_engine: HardFilterEngine,
    listing_factory: Callable[..., PropertyListing],
) -> None:
    _, listing_repository = repository
    first = listing_factory(source_listing_id="one")
    second = listing_factory(source_listing_id="two", has_parking=None)
    failed = ParsedEmailResult(
        message_id="broken-message",
        parser_name=None,
        listings=[],
        errors=["Message normalization failed (ValueError)."],
    )

    summary = run_gmail_batch(
        FakeBatchProvider([failed, parsed_result(first, second)]),  # type: ignore[arg-type]
        filter_engine,
        listing_repository,
        TelegramNotificationService(FakeTelegramSender()),
        dry_run=False,
    )

    assert summary.processed_messages == 2
    assert summary.parsed_listings == 2
    assert len(summary.errors) == 1
    assert summary.event_counts[ListingEventType.NEW] == 2


class ReadOnlySpyRepository:
    def __init__(self) -> None:
        self.reads = 0
        self.writes = 0

    def get_listing(self, source: str, source_listing_id: str) -> None:
        self.reads += 1
        return None

    def upsert_observation(self, listing: PropertyListing) -> None:
        self.writes += 1
        raise AssertionError("Dry run attempted persistence")


class FailingNotificationService:
    def notify(self, result: object) -> None:
        raise AssertionError("Dry run attempted Telegram delivery")


def test_dry_run_reads_state_without_database_or_telegram_mutation(
    filter_engine: HardFilterEngine,
    listing_factory: Callable[..., PropertyListing],
) -> None:
    repository = ReadOnlySpyRepository()
    listing = listing_factory(source_listing_id="dry-run", has_parking=None)

    summary = run_gmail_batch(
        FakeBatchProvider([parsed_result(listing)]),  # type: ignore[arg-type]
        filter_engine,
        repository,  # type: ignore[arg-type]
        FailingNotificationService(),  # type: ignore[arg-type]
        dry_run=True,
    )

    assert repository.reads == 1
    assert repository.writes == 0
    assert summary.event_counts[ListingEventType.NEW] == 1
    assert summary.dry_run_results[0].would_notify is True
    assert summary.telegram_sent == 0


def test_dry_run_without_database_reports_unknown_event(
    filter_engine: HardFilterEngine,
    listing_factory: Callable[..., PropertyListing],
) -> None:
    listing = listing_factory(source_listing_id="unknown")

    summary = run_gmail_batch(
        FakeBatchProvider([parsed_result(listing)]),  # type: ignore[arg-type]
        filter_engine,
        None,
        None,
        dry_run=True,
    )

    assert summary.unknown_events == 1
    assert summary.dry_run_results[0].would_notify is None


class FakeGmailReader:
    def __init__(self, good_message: dict[str, Any]) -> None:
        self.good_message = good_message
        self.operations: list[str] = []

    def search_message_ids(self, query: str, max_results: int = 20) -> list[str]:
        self.operations.append("search")
        return ["broken", "good"]

    def fetch_message(self, message_id: str) -> dict[str, Any]:
        self.operations.append(f"fetch:{message_id}")
        if message_id == "broken":
            raise ValueError("malformed")
        return self.good_message


def test_malformed_email_does_not_prevent_next_read_only_message() -> None:
    html = """
    <div><h2>Valid email listing</h2><p>Kraków, małopolskie</p>
    <span>800 000 zł</span><span>70,00 m²</span><span>2 pokoje</span>
    <a href="https://clicks.alerts.otodom.pl/x">Zobacz ogłoszenie</a></div>
    """
    message = {
        "id": "good",
        "payload": {
            "mimeType": "text/html",
            "headers": [
                {
                    "name": "From",
                    "value": "zapisane-wyszukiwania@alerts.otodom.pl",
                },
                {
                    "name": "Subject",
                    "value": "Kraków +15km, mieszkania na sprzedaż",
                },
            ],
            "body": {"data": _encode_html(html)},
        },
    }
    reader = FakeGmailReader(message)
    provider = GmailEmailIngestionProvider(
        reader,
        [OtodomEmailParser()],
        query="custom-query",
        max_results=2,
    )

    results = provider.fetch_email_results()

    assert len(results) == 2
    assert results[0].errors
    assert len(results[1].listings) == 1
    assert reader.operations == ["search", "fetch:broken", "fetch:good"]


def test_unmatched_email_is_safely_skipped(filter_engine: HardFilterEngine) -> None:
    result = ParsedEmailResult("unmatched", None, [])

    summary = run_gmail_batch(
        FakeBatchProvider([result]),  # type: ignore[arg-type]
        filter_engine,
        None,
        None,
        dry_run=True,
    )

    assert summary.processed_messages == 1
    assert summary.parsed_listings == 0
    assert summary.errors == []


def test_query_override_is_parsed_without_external_access() -> None:
    query = "in:anywhere newer_than:1d from:(zapisane-wyszukiwania@alerts.otodom.pl)"

    arguments = parse_runner_arguments(["--dry-run", "--query", query])

    assert arguments.dry_run is True
    assert arguments.query == query


def _encode_html(value: str) -> str:
    import base64

    return base64.urlsafe_b64encode(value.encode()).decode().rstrip("=")
