"""Integration tests for the manual Gmail monitoring runner."""

from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import sessionmaker

from app.config_loader import load_search_profile
from app.database import ListingRepository, create_database_engine, initialize_database
from app.database.models import (
    ListingRecord,
    NotificationOutboxRecord,
    PriceHistoryRecord,
    PropertyCluster,
    PropertyClusterMember,
)
from app.deduplication import ClusterService
from app.events import ListingEventType
from app.filters import FilterDecision, HardFilterEngine
from app.gmail import GmailEmailIngestionProvider, ParsedEmailResult
from app.gmail.parsers import OtodomEmailParser
from app.models.property_listing import PropertyCondition, PropertyListing
from app.monitoring.gmail_runner import (
    DEFAULT_GMAIL_QUERY,
    parse_runner_arguments,
    run_gmail_batch,
)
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
    reply_markups: list[dict[str, object] | None] = field(default_factory=list)

    def send_message(self, text: str, *, reply_markup: dict[str, object] | None = None) -> None:
        self.messages.append(text)
        self.reply_markups.append(reply_markup)


@pytest.fixture
def listing_factory() -> Callable[..., PropertyListing]:
    baseline = MockSourceAdapter().fetch_listings()[0]

    def create(**changes: Any) -> PropertyListing:
        data = baseline.model_dump(exclude={"price_per_m2_pln"})
        # Notification/retry fixtures need an explicitly finished baseline.
        # Missing-condition scenarios below still opt into condition=None.
        data["condition"] = PropertyCondition.MODERN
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


def parsed_result(
    *listings: PropertyListing, observed_at: datetime | None = None
) -> ParsedEmailResult:
    return ParsedEmailResult(
        message_id="gmail-1",
        parser_name="OtodomEmailParser",
        listings=list(listings),
        observed_at=observed_at,
    )


def test_new_match_and_review_notify(
    repository: tuple[Engine, ListingRepository],
    filter_engine: HardFilterEngine,
    listing_factory: Callable[..., PropertyListing],
) -> None:
    engine, listing_repository = repository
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
    assert summary.telegram_sent == 1
    assert len(sender.messages) == 1
    from app.telegram.controls import followup_reply_markup

    assert sender.reply_markups == [followup_reply_markup(listing_repository, 1)]
    assert listing_repository.get_listing("mock", "review") is not None
    assert len(_outbox_rows(engine)) == 1
    assert summary.policy_skips == [
        (
            "mock:review",
            "Buyer fit is LOW_PRIORITY; immediate notification is suppressed.",
        )
    ]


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
    assert len(sender.messages) == 0


def test_price_drop_review_with_unknown_parking_is_silent_and_increase_skips(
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
    assert drop.telegram_sent == 0
    assert drop.telegram_skipped == 1
    assert increase.event_counts[ListingEventType.PRICE_INCREASE] == 1
    assert increase.telegram_sent == 0
    assert increase.telegram_skipped == 1


def test_trivial_drop_is_persisted_and_next_drop_uses_latest_price(
    repository: tuple[Engine, ListingRepository],
    filter_engine: HardFilterEngine,
    listing_factory: Callable[..., PropertyListing],
) -> None:
    engine, listing_repository = repository
    sender = FakeTelegramSender()
    notifications = TelegramNotificationService(sender)
    start = datetime(2026, 10, 1, tzinfo=UTC)
    original = listing_factory(
        source_listing_id="tiny-drop-history",
        price_pln=850_000,
        has_parking=None,
        fetched_at=start,
    )
    trivial_drop = original.model_copy(
        update={"price_pln": 849_919, "fetched_at": start + timedelta(hours=1)}
    )
    later_drop = original.model_copy(
        update={"price_pln": 845_669, "fetched_at": start + timedelta(hours=2)}
    )

    run_gmail_batch(
        FakeBatchProvider([parsed_result(original, observed_at=start)]),  # type: ignore[arg-type]
        filter_engine,
        listing_repository,
        notifications,
        dry_run=False,
    )
    suppressed = run_gmail_batch(
        FakeBatchProvider(
            [parsed_result(trivial_drop, observed_at=start + timedelta(hours=1))]
        ),  # type: ignore[arg-type]
        filter_engine,
        listing_repository,
        notifications,
        dry_run=False,
    )
    later = run_gmail_batch(
        FakeBatchProvider(
            [parsed_result(later_drop, observed_at=start + timedelta(hours=2))]
        ),  # type: ignore[arg-type]
        filter_engine,
        listing_repository,
        notifications,
        dry_run=False,
    )

    history = listing_repository.get_price_history(
        original.source, "tiny-drop-history"
    )
    persisted = listing_repository.get_listing(original.source, "tiny-drop-history")
    assert suppressed.event_counts[ListingEventType.PRICE_DROP] == 1
    assert suppressed.telegram_sent == 0
    assert "meaningful notification threshold" in suppressed.policy_skips[0][1]
    assert [
        (row.previous_price_pln, row.new_price_pln) for row in history
    ] == [(850_000, 849_919), (849_919, 845_669)]
    assert persisted is not None and persisted.price_pln == 845_669
    assert later.event_counts[ListingEventType.PRICE_DROP] == 1
    assert _outbox_rows(engine) == []
    assert sender.messages == []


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


@dataclass
class SelectiveFailingSender:
    fail_titles: set[str]
    messages: list[str] = field(default_factory=list)
    reply_markups: list[dict[str, object] | None] = field(default_factory=list)

    def send_message(self, text: str, *, reply_markup: dict[str, object] | None = None) -> None:
        if any(title in text for title in self.fail_titles):
            raise RuntimeError("offline Telegram")
        self.messages.append(text)
        self.reply_markups.append(reply_markup)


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
    assert summary.dry_run_results[0].would_notify is False
    assert "LOW_PRIORITY" in summary.dry_run_results[0].telegram_reason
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


@pytest.mark.parametrize(
    ("stored_price", "incoming_price", "expected"),
    [
        (800_000, 800_000, ListingEventType.UNCHANGED),
        (800_000, 775_000, ListingEventType.PRICE_DROP),
        (800_000, 825_000, ListingEventType.PRICE_INCREASE),
    ],
)
def test_dry_run_simulates_existing_listing_events_without_writes(
    repository: tuple[Engine, ListingRepository],
    filter_engine: HardFilterEngine,
    listing_factory: Callable[..., PropertyListing],
    stored_price: int,
    incoming_price: int,
    expected: ListingEventType,
) -> None:
    engine, listing_repository = repository
    stored = listing_factory(source_listing_id="event", price_pln=stored_price)
    listing_repository.upsert_observation(stored)
    before = _database_state(engine)

    summary = run_gmail_batch(
        FakeBatchProvider([parsed_result(
            listing_factory(source_listing_id="event", price_pln=incoming_price)
        )]),  # type: ignore[arg-type]
        filter_engine,
        listing_repository,
        FailingNotificationService(),  # type: ignore[arg-type]
        dry_run=True,
    )

    assert summary.dry_run_results[0].event_type is expected
    assert _database_state(engine) == before


def test_confirmed_duplicate_new_is_suppressed_but_possible_is_not(
    repository: tuple[Engine, ListingRepository],
    filter_engine: HardFilterEngine,
    listing_factory: Callable[..., PropertyListing],
) -> None:
    engine, listing_repository = repository
    existing = listing_factory(source="morizon", source_listing_id="existing")
    listing_repository.upsert_observation(existing)
    ClusterService(listing_repository.session_factory).assign_listing(
        existing.source, existing.source_listing_id
    )
    confirmed = listing_factory(source="gratka", source_listing_id="confirmed")

    confirmed_summary = run_gmail_batch(
        FakeBatchProvider([parsed_result(confirmed)]),  # type: ignore[arg-type]
        filter_engine,
        listing_repository,
        FailingNotificationService(),  # type: ignore[arg-type]
        dry_run=True,
    )

    result = confirmed_summary.dry_run_results[0]
    assert result.event_type is ListingEventType.NEW
    assert result.confirmed_cluster_id is not None
    assert result.telegram_action == "WOULD_SUPPRESS_DUPLICATE"

    possible = listing_factory(
        source="nieruchomosci-online",
        source_listing_id="possible",
        title="Different development unit",
        district=None,
        neighbourhood=None,
        street=None,
        floor=None,
        total_floors=None,
        construction_year=None,
    )
    possible_existing = listing_factory(
        source="otodom",
        source_listing_id="possible-existing",
        title="Another generic offer",
        district=None,
        neighbourhood=None,
        street=None,
        floor=None,
        total_floors=None,
        construction_year=None,
    )
    listing_repository.upsert_observation(possible_existing)
    ClusterService(listing_repository.session_factory).assign_listing(
        possible_existing.source, possible_existing.source_listing_id
    )
    possible_summary = run_gmail_batch(
        FakeBatchProvider([parsed_result(possible)]),  # type: ignore[arg-type]
        filter_engine,
        listing_repository,
        FailingNotificationService(),  # type: ignore[arg-type]
        dry_run=True,
    )

    possible_result = possible_summary.dry_run_results[0]
    assert possible_result.confirmed_cluster_id is None
    assert possible_result.possible_duplicate_ids
    assert possible_result.telegram_action == "SILENT"
    assert "retained in inventory" in possible_result.telegram_reason


def test_repeated_dry_run_is_identical_and_does_not_call_notification_service(
    repository: tuple[Engine, ListingRepository],
    filter_engine: HardFilterEngine,
    listing_factory: Callable[..., PropertyListing],
) -> None:
    engine, listing_repository = repository
    provider = FakeBatchProvider([parsed_result(listing_factory(source_listing_id="twice"))])
    before = _database_state(engine)

    first = run_gmail_batch(
        provider,  # type: ignore[arg-type]
        filter_engine,
        listing_repository,
        FailingNotificationService(),  # type: ignore[arg-type]
        dry_run=True,
    )
    second = run_gmail_batch(
        provider,  # type: ignore[arg-type]
        filter_engine,
        listing_repository,
        FailingNotificationService(),  # type: ignore[arg-type]
        dry_run=True,
    )

    assert first == second
    assert _database_state(engine) == before


@pytest.mark.parametrize(
    ("classification", "listing_changes", "expected_sent"),
    [
        (
            "strong",
            {
                "price_pln": 550_000,
                "area_m2": 95.0,
                "construction_year": 2022,
                "condition": "modern",
                "has_parking": True,
                "has_garden": True,
            },
            True,
        ),
        (
            "worth",
            {
                "price_pln": 850_000,
                "construction_year": None,
                "condition": None,
                "has_parking": True,
                "has_garden": False,
            },
            False,
        ),
        (
            "low",
            {
                "price_pln": 895_000,
                "area_m2": 61.0,
                "district": None,
                "construction_year": None,
                "condition": None,
                "has_parking": None,
                "has_garden": None,
            },
            False,
        ),
    ],
)
def test_new_buyer_fit_controls_notification_intent(
    repository: tuple[Engine, ListingRepository],
    filter_engine: HardFilterEngine,
    listing_factory: Callable[..., PropertyListing],
    classification: str,
    listing_changes: dict[str, Any],
    expected_sent: bool,
) -> None:
    engine, listing_repository = repository
    sender = FakeTelegramSender()
    listing = listing_factory(
        source_listing_id=f"new-{classification}", **listing_changes
    )

    summary = run_gmail_batch(
        FakeBatchProvider([parsed_result(listing)]),  # type: ignore[arg-type]
        filter_engine,
        listing_repository,
        TelegramNotificationService(sender),
        dry_run=False,
    )

    assert listing_repository.get_listing(listing.source, listing.source_listing_id)
    # Initial observations establish the current price; a later change writes history.
    assert _price_history_count(engine) == 0
    assert len(sender.messages) == int(expected_sent)
    if expected_sent:
        assert sender.reply_markups[0] is not None
        assert "fu:" in str(sender.reply_markups[0])
    else:
        assert sender.reply_markups == []
    assert len(_outbox_rows(engine)) == int(expected_sent)
    assert summary.telegram_sent == int(expected_sent)
    assert summary.telegram_skipped == int(not expected_sent)


@pytest.mark.parametrize(
    ("classification", "listing_changes", "expected_sent"),
    [
        (
            "strong",
            {
                "price_pln": 550_000,
                "area_m2": 95.0,
                "construction_year": 2022,
                "condition": "modern",
                "has_parking": True,
                "has_garden": True,
            },
            True,
        ),
        (
            "worth",
            {
                "price_pln": 850_000,
                "construction_year": None,
                "condition": None,
                "has_parking": True,
                "has_garden": False,
            },
            False,
        ),
        (
            "low",
            {
                "price_pln": 895_000,
                "area_m2": 61.0,
                "district": None,
                "construction_year": None,
                "condition": None,
                "has_parking": None,
                "has_garden": None,
            },
            False,
        ),
    ],
)
def test_price_drop_buyer_fit_controls_notification_intent(
    repository: tuple[Engine, ListingRepository],
    filter_engine: HardFilterEngine,
    listing_factory: Callable[..., PropertyListing],
    classification: str,
    listing_changes: dict[str, Any],
    expected_sent: bool,
) -> None:
    engine, listing_repository = repository
    current = listing_factory(
        source_listing_id=f"drop-{classification}", **listing_changes
    )
    listing_repository.upsert_observation(
        current.model_copy(update={"price_pln": current.price_pln + 25_000})
    )
    sender = FakeTelegramSender()

    summary = run_gmail_batch(
        FakeBatchProvider([parsed_result(current)]),  # type: ignore[arg-type]
        filter_engine,
        listing_repository,
        TelegramNotificationService(sender),
        dry_run=False,
    )

    assert summary.event_counts[ListingEventType.PRICE_DROP] == 1
    assert _price_history_count(engine) == 1
    assert len(sender.messages) == int(expected_sent)
    if expected_sent:
        assert sender.reply_markups[0] is not None
        assert "fu:" in str(sender.reply_markups[0])
    else:
        assert sender.reply_markups == []
    assert len(_outbox_rows(engine)) == int(expected_sent)
    assert summary.telegram_sent == int(expected_sent)
    assert summary.telegram_skipped == int(not expected_sent)


def test_low_priority_dry_run_reports_explicit_suppression(
    repository: tuple[Engine, ListingRepository],
    filter_engine: HardFilterEngine,
    listing_factory: Callable[..., PropertyListing],
) -> None:
    _, listing_repository = repository
    low_priority = listing_factory(
        source_listing_id="dry-low-priority",
        price_pln=895_000,
        area_m2=61.0,
        district=None,
        construction_year=None,
        condition=None,
        has_parking=None,
        has_garden=None,
    )

    summary = run_gmail_batch(
        FakeBatchProvider([parsed_result(low_priority)]),  # type: ignore[arg-type]
        filter_engine,
        listing_repository,
        FailingNotificationService(),  # type: ignore[arg-type]
        dry_run=True,
    )

    result = summary.dry_run_results[0]
    assert result.telegram_action == "WOULD_SUPPRESS_LOW_PRIORITY"
    assert "LOW_PRIORITY" in result.telegram_reason


def test_low_priority_becoming_worth_on_price_drop_can_notify(
    repository: tuple[Engine, ListingRepository],
    filter_engine: HardFilterEngine,
    listing_factory: Callable[..., PropertyListing],
) -> None:
    engine, listing_repository = repository
    low_priority = listing_factory(
        source_listing_id="reclassified-on-drop",
        price_pln=895_000,
        area_m2=61.0,
        district=None,
        construction_year=None,
        condition=None,
        has_parking=None,
        has_garden=None,
    )
    listing_repository.upsert_observation(low_priority)
    improved = low_priority.model_copy(
        update={
            "price_pln": 700_000,
            "area_m2": 61.0,
            "rooms": 3,
            "city": "Wieliczka",
            "street": "Lipowa 12",
            "construction_year": 2010,
            "condition": PropertyCondition.MODERN,
            "has_parking": True,
            "has_garden": True,
            "has_terrace": True,
            "has_balcony": True,
        }
    )
    sender = FakeTelegramSender()

    summary = run_gmail_batch(
        FakeBatchProvider([parsed_result(improved)]),  # type: ignore[arg-type]
        filter_engine,
        listing_repository,
        TelegramNotificationService(sender),
        dry_run=False,
    )

    assert summary.event_counts[ListingEventType.PRICE_DROP] == 1
    assert summary.telegram_sent == 1
    assert len(sender.messages) == 1
    assert _outbox_rows(engine) == [("DELIVERED", 1, ListingEventType.PRICE_DROP.value)]


def test_feature_only_reclassification_remains_silent_as_unchanged(
    repository: tuple[Engine, ListingRepository],
    filter_engine: HardFilterEngine,
    listing_factory: Callable[..., PropertyListing],
) -> None:
    _, listing_repository = repository
    low_priority = listing_factory(
        source_listing_id="reclassified-without-event",
        price_pln=895_000,
        area_m2=61.0,
        district=None,
        construction_year=None,
        condition=None,
        has_parking=None,
        has_garden=None,
    )
    listing_repository.upsert_observation(low_priority)
    improved = low_priority.model_copy(
        update={"has_parking": True, "has_garden": False}
    )
    sender = FakeTelegramSender()

    summary = run_gmail_batch(
        FakeBatchProvider([parsed_result(improved)]),  # type: ignore[arg-type]
        filter_engine,
        listing_repository,
        TelegramNotificationService(sender),
        dry_run=False,
    )

    assert summary.event_counts[ListingEventType.UNCHANGED] == 1
    assert summary.telegram_sent == 0
    assert sender.messages == []


def test_default_query_contains_every_supported_sender() -> None:
    assert "zapisane-wyszukiwania@alerts.otodom.pl" in DEFAULT_GMAIL_QUERY
    assert "powiadomienia@gratka.pl" in DEFAULT_GMAIL_QUERY
    assert "powiadomienia@morizon.pl" in DEFAULT_GMAIL_QUERY
    assert "support@nieruchomosci-online.pl" in DEFAULT_GMAIL_QUERY


def test_failed_new_stays_pending_and_next_run_retries_without_duplicate(
    repository: tuple[Engine, ListingRepository],
    filter_engine: HardFilterEngine,
    listing_factory: Callable[..., PropertyListing],
) -> None:
    engine, listing_repository = repository
    listing = listing_factory(source_listing_id="retry-new", title="Retry this listing")
    failing = SelectiveFailingSender({listing.title})

    first = run_gmail_batch(
        FakeBatchProvider([parsed_result(listing)]),  # type: ignore[arg-type]
        filter_engine,
        listing_repository,
        TelegramNotificationService(failing),
        dry_run=False,
    )

    assert first.errors
    assert _outbox_rows(engine) == [("PENDING", 1, ListingEventType.NEW.value)]
    from app.telegram.controls import followup_reply_markup

    expected_keyboard = followup_reply_markup(listing_repository, 1)

    successful = FakeTelegramSender()
    second = run_gmail_batch(
        FakeBatchProvider([parsed_result(listing)]),  # type: ignore[arg-type]
        filter_engine,
        listing_repository,
        TelegramNotificationService(successful),
        dry_run=False,
    )
    third = run_gmail_batch(
        FakeBatchProvider([parsed_result(listing)]),  # type: ignore[arg-type]
        filter_engine,
        listing_repository,
        TelegramNotificationService(successful),
        dry_run=False,
    )

    assert second.event_counts[ListingEventType.UNCHANGED] == 1
    assert second.telegram_sent == 1
    assert len(successful.messages) == 1
    assert successful.reply_markups[0] is not None
    assert "fu:" in str(successful.reply_markups[0])
    assert successful.reply_markups == [expected_keyboard]
    assert _outbox_rows(engine) == [("DELIVERED", 2, ListingEventType.NEW.value)]
    assert third.telegram_sent == 0
    assert len(successful.messages) == 1


def test_price_drop_failure_is_retried_and_unchanged_creates_no_new_intent(
    repository: tuple[Engine, ListingRepository],
    filter_engine: HardFilterEngine,
    listing_factory: Callable[..., PropertyListing],
) -> None:
    engine, listing_repository = repository
    original = listing_factory(source_listing_id="retry-drop", price_pln=850_000)
    sender = FakeTelegramSender()
    service = TelegramNotificationService(sender)
    run_gmail_batch(
        FakeBatchProvider([parsed_result(original)]),  # type: ignore[arg-type]
        filter_engine,
        listing_repository,
        service,
        dry_run=False,
    )
    dropped = listing_factory(source_listing_id="retry-drop", price_pln=800_000)
    failure = SelectiveFailingSender({dropped.title})
    run_gmail_batch(
        FakeBatchProvider([parsed_result(dropped)]),  # type: ignore[arg-type]
        filter_engine,
        listing_repository,
        TelegramNotificationService(failure),
        dry_run=False,
    )

    assert _outbox_rows(engine)[-1] == (
        "PENDING",
        1,
        ListingEventType.PRICE_DROP.value,
    )
    run_gmail_batch(
        FakeBatchProvider([parsed_result(dropped)]),  # type: ignore[arg-type]
        filter_engine,
        listing_repository,
        service,
        dry_run=False,
    )

    rows = _outbox_rows(engine)
    assert len(rows) == 2
    assert rows[-1] == ("DELIVERED", 2, ListingEventType.PRICE_DROP.value)


def test_one_delivery_failure_does_not_stop_later_listing(
    repository: tuple[Engine, ListingRepository],
    filter_engine: HardFilterEngine,
    listing_factory: Callable[..., PropertyListing],
) -> None:
    _, listing_repository = repository
    failed = listing_factory(source_listing_id="failed", title="Fail first")
    successful = listing_factory(source_listing_id="successful", title="Continue second")
    sender = SelectiveFailingSender({failed.title})

    summary = run_gmail_batch(
        FakeBatchProvider([parsed_result(failed, successful)]),  # type: ignore[arg-type]
        filter_engine,
        listing_repository,
        TelegramNotificationService(sender),
        dry_run=False,
    )

    assert len(summary.errors) == 1
    assert summary.telegram_sent == 1
    assert any(successful.title in message for message in sender.messages)


def test_dry_run_reports_retry_without_changing_attempt_count(
    repository: tuple[Engine, ListingRepository],
    filter_engine: HardFilterEngine,
    listing_factory: Callable[..., PropertyListing],
) -> None:
    engine, listing_repository = repository
    listing = listing_factory(source_listing_id="dry-pending")
    listing_repository.upsert_observation(listing)
    listing_repository.enqueue_notification(
        listing,
        event_key="dry-pending-key",
        event_type=ListingEventType.NEW.value,
        rendered_message="safe payload",
    )
    before = _outbox_rows(engine)

    summary = run_gmail_batch(
        FakeBatchProvider([parsed_result(listing)]),  # type: ignore[arg-type]
        filter_engine,
        listing_repository,
        FailingNotificationService(),  # type: ignore[arg-type]
        dry_run=True,
    )

    assert summary.dry_run_results[0].telegram_action == "WOULD_RETRY"
    assert _outbox_rows(engine) == before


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


def _database_state(
    engine: Engine,
) -> tuple[int, int, int, int, tuple[tuple[object, ...], ...]]:
    with sessionmaker(engine)() as session:
        rows = session.execute(select(
            ListingRecord.id,
            ListingRecord.price_pln,
            ListingRecord.last_seen_at,
            ListingRecord.opportunity_score,
            ListingRecord.translated_title_tr,
        ).order_by(ListingRecord.id)).all()
        return (
            session.scalar(select(func.count()).select_from(ListingRecord)) or 0,
            session.scalar(select(func.count()).select_from(PriceHistoryRecord)) or 0,
            session.scalar(select(func.count()).select_from(PropertyCluster)) or 0,
            session.scalar(select(func.count()).select_from(PropertyClusterMember)) or 0,
            tuple(tuple(row) for row in rows),
        )


def _outbox_rows(engine: Engine) -> list[tuple[str, int, str]]:
    with sessionmaker(engine)() as session:
        return list(session.execute(select(
            NotificationOutboxRecord.status,
            NotificationOutboxRecord.attempts,
            NotificationOutboxRecord.event_type,
        ).order_by(NotificationOutboxRecord.id)).all())


def _price_history_count(engine: Engine) -> int:
    with sessionmaker(engine)() as session:
        return session.scalar(select(func.count()).select_from(PriceHistoryRecord)) or 0
