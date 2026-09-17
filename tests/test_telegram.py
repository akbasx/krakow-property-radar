"""Tests for Telegram settings, policy, formatting, delivery, and dry runs."""

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest

from app.events import ListingEventType, detect_listing_event
from app.filters import FilterDecision, FilterResult
from app.models.property_listing import PropertyListing
from app.monitoring import MonitoringResult
from app.sources import MockSourceAdapter
from app.telegram import (
    NotificationPolicy,
    TelegramClient,
    TelegramConfigurationError,
    TelegramDeliveryError,
    TelegramMessageFormatter,
    TelegramNotificationService,
    TelegramSettings,
)
from app.telegram.preview import main as preview_main


@pytest.fixture
def listing_factory() -> Callable[..., PropertyListing]:
    baseline = MockSourceAdapter().fetch_listings()[0]

    def create(**changes: Any) -> PropertyListing:
        data = baseline.model_dump(exclude={"price_per_m2_pln"})
        data.update(changes)
        return PropertyListing.model_validate(data)

    return create


def monitoring_result(
    current: PropertyListing,
    *,
    decision: FilterDecision = FilterDecision.MATCH,
    previous: PropertyListing | None = None,
    without_event: bool = False,
) -> MonitoringResult:
    filter_result = FilterResult(decision, current, [])
    event = None if without_event else detect_listing_event(current, previous)
    return MonitoringResult(current, filter_result, event, without_event, None)


def test_settings_load_valid_environment() -> None:
    settings = TelegramSettings.from_environment(
        environment={"TELEGRAM_BOT_TOKEN": "test-token", "TELEGRAM_CHAT_ID": "12345"}
    )

    assert settings.bot_token == "test-token"
    assert settings.chat_id == "12345"


def test_missing_settings_fail_only_when_requested(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)

    MockSourceAdapter().fetch_listings()

    with pytest.raises(TelegramConfigurationError, match="TELEGRAM_BOT_TOKEN"):
        TelegramSettings.from_environment(load_env_file=False)


def test_missing_chat_id_fails_without_exposing_token() -> None:
    token = "super-secret-token"

    with pytest.raises(TelegramConfigurationError, match="TELEGRAM_CHAT_ID") as captured:
        TelegramSettings.from_environment(environment={"TELEGRAM_BOT_TOKEN": token})

    assert token not in str(captured.value)


def test_client_uses_configured_chat_id() -> None:
    captured_payload: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured_payload.update(request.read() and __import__("json").loads(request.content))
        return httpx.Response(200, json={"ok": True}, request=request)

    with httpx.Client(transport=httpx.MockTransport(handler)) as http_client:
        client = TelegramClient(
            TelegramSettings("test-token", "configured-chat"), http_client=http_client
        )
        client.send_message("Hello")

    assert captured_payload == {"chat_id": "configured-chat", "text": "Hello"}


@pytest.mark.parametrize(
    "response_factory",
    [
        lambda request: httpx.Response(500, text="failure", request=request),
        lambda request: httpx.Response(200, json={"ok": False}, request=request),
    ],
)
def test_client_failure_is_sanitized(
    response_factory: Callable[[httpx.Request], httpx.Response],
) -> None:
    token = "never-show-this-token"
    transport = httpx.MockTransport(response_factory)

    with httpx.Client(transport=transport) as http_client:
        client = TelegramClient(TelegramSettings(token, "123"), http_client=http_client)
        with pytest.raises(TelegramDeliveryError) as captured:
            client.send_message("Hello")

    assert token not in str(captured.value)


def test_new_formatter_contains_expected_details(
    listing_factory: Callable[..., PropertyListing],
) -> None:
    listing = listing_factory(
        source="fixture_source",
        title="Modern 3-room apartment",
        price_pln=899_000,
        area_m2=68.0,
        url="https://example.invalid/listing/123",
    )

    message = TelegramMessageFormatter().format(monitoring_result(listing))

    assert "🏠 NEW PROPERTY" in message
    assert f"{listing.district}, {listing.city}" in message
    assert "899,000 PLN" in message
    assert "13,220.59 PLN/m²" in message
    assert "Filter: MATCH" in message
    assert "https://example.invalid/listing/123" in message


def test_price_drop_formatter_reuses_event_differences(
    listing_factory: Callable[..., PropertyListing],
) -> None:
    previous = listing_factory(price_pln=949_000)
    current = listing_factory(price_pln=899_000)

    message = TelegramMessageFormatter().format(
        monitoring_result(current, previous=previous)
    )

    assert "💰 PRICE DROP" in message
    assert "Previous: 949,000 PLN" in message
    assert "Current: 899,000 PLN" in message
    assert "Drop: 50,000 PLN (-5.27%)" in message


def test_formatter_shows_review_and_handles_missing_optional_values(
    listing_factory: Callable[..., PropertyListing],
) -> None:
    listing = listing_factory(
        district=None,
        construction_year=None,
        has_garden=None,
        has_parking=None,
    )

    message = TelegramMessageFormatter().format(
        monitoring_result(listing, decision=FilterDecision.REVIEW)
    )

    assert f"\n\n{listing.city}\n\n" in message
    assert "Filter: REVIEW" in message
    assert "Parking: Unknown" in message
    assert "Garden: Unknown" in message
    assert "Built:" not in message


@pytest.mark.parametrize("decision", [FilterDecision.MATCH, FilterDecision.REVIEW])
@pytest.mark.parametrize("event_kind", ["new", "drop"])
def test_policy_notifies_supported_events(
    listing_factory: Callable[..., PropertyListing],
    decision: FilterDecision,
    event_kind: str,
) -> None:
    current = listing_factory(price_pln=850_000)
    previous = listing_factory(price_pln=900_000) if event_kind == "drop" else None

    outcome = NotificationPolicy().evaluate(
        monitoring_result(current, decision=decision, previous=previous)
    )

    assert outcome.should_notify is True
    assert outcome.skipped_reason is None


@pytest.mark.parametrize(
    ("decision", "previous_price", "without_event"),
    [
        (FilterDecision.MATCH, 850_000, False),
        (FilterDecision.MATCH, 800_000, False),
        (FilterDecision.REJECT, None, False),
        (FilterDecision.MATCH, None, True),
    ],
)
def test_policy_skips_ineligible_results(
    listing_factory: Callable[..., PropertyListing],
    decision: FilterDecision,
    previous_price: int | None,
    without_event: bool,
) -> None:
    current = listing_factory(price_pln=850_000)
    previous = (
        listing_factory(price_pln=previous_price) if previous_price is not None else None
    )

    outcome = NotificationPolicy().evaluate(
        monitoring_result(
            current,
            decision=decision,
            previous=previous,
            without_event=without_event,
        )
    )

    assert outcome.should_notify is False
    assert outcome.skipped_reason


@dataclass
class FakeTelegramClient:
    messages: list[str] = field(default_factory=list)

    def send_message(self, text: str) -> None:
        self.messages.append(text)


def test_notification_service_sends_eligible_message(
    listing_factory: Callable[..., PropertyListing],
) -> None:
    client = FakeTelegramClient()
    service = TelegramNotificationService(client)

    result = service.notify(monitoring_result(listing_factory()))

    assert result.sent is True
    assert result.event_type is ListingEventType.NEW
    assert result.rendered_message == client.messages[0]


def test_notification_service_skips_ineligible_message(
    listing_factory: Callable[..., PropertyListing],
) -> None:
    client = FakeTelegramClient()
    service = TelegramNotificationService(client)
    result = service.notify(
        monitoring_result(listing_factory(), decision=FilterDecision.REJECT)
    )

    assert result.sent is False
    assert result.rendered_message is None
    assert result.skipped_reason
    assert client.messages == []


def test_dry_run_renders_without_calling_client(
    listing_factory: Callable[..., PropertyListing],
) -> None:
    client = FakeTelegramClient()
    service = TelegramNotificationService(client, dry_run=True)

    result = service.notify(monitoring_result(listing_factory()))

    assert result.sent is False
    assert result.rendered_message is not None
    assert result.skipped_reason == "Dry run: message was not sent."
    assert client.messages == []


def test_preview_needs_no_credentials_or_network(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)

    def fail_on_network(*args: object, **kwargs: object) -> None:
        raise AssertionError("Preview attempted network access")

    monkeypatch.setattr(httpx, "Client", fail_on_network)

    preview_main()
    output = capsys.readouterr().out

    assert "=== NEW ALERT PREVIEW ===" in output
    assert "🏠 NEW PROPERTY" in output
    assert "=== PRICE DROP ALERT PREVIEW ===" in output
    assert "💰 PRICE DROP" in output
