"""Tests for Telegram settings, policy, formatting, delivery, and dry runs."""

import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from html import escape
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

from app.analytics import (
    BenchmarkEngine,
    BenchmarkScope,
    EvidenceQuality,
    InventoryObservation,
    ListingMarketContext,
    ListingMarketContextService,
    RelativeLabel,
)
from app.database import ListingRepository, create_database_engine, initialize_database
from app.database.models import (
    BuyerPropertyFollowup,
    ListingRecord,
    ManualListingEnrichment,
    NotificationOutboxRecord,
    PriceHistoryRecord,
    PropertyCluster,
)
from app.events import ListingEventType, detect_listing_event
from app.filters import FilterDecision, FilterResult
from app.location_classification import BuyerLocationClass
from app.models.property_listing import PropertyCondition, PropertyListing
from app.monitoring import MonitoringResult
from app.scoring import (
    BuyerAssessment,
    OpportunityScore,
    OpportunityTier,
    RecommendationClass,
    RecommendationConfidence,
)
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
from app.telegram import preview as telegram_preview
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
    reasons: list[str] | None = None,
    opportunity: OpportunityScore | None = None,
    market_context=None,
) -> MonitoringResult:
    filter_result = FilterResult(decision, current, reasons or [])
    event = None if without_event else detect_listing_event(current, previous)
    return MonitoringResult(
        current,
        filter_result,
        event,
        without_event,
        None,
        opportunity,
        market_context=market_context,
    )


def market_context(listing: PropertyListing):
    now = __import__("datetime").datetime.now(__import__("datetime").UTC)
    observations = [
        InventoryObservation(
            index,
            listing.model_copy(
                update={
                    "source_listing_id": f"benchmark-{index}",
                    "price_pln": price_per_m2 * 100,
                    "area_m2": 100.0,
                }
            ),
            now,
        )
        for index, price_per_m2 in enumerate(
            (10_000, 11_000, 12_000, 13_000, 14_000), 1
        )
    ]
    return ListingMarketContextService(BenchmarkEngine(observations)).evaluate(listing)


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

    assert captured_payload == {
        "chat_id": "configured-chat",
        "text": "Hello",
        "parse_mode": "HTML",
        "link_preview_options": {"is_disabled": False},
    }


def test_client_can_send_inline_reply_markup() -> None:
    captured_payload: dict[str, object] = {}
    markup = {"inline_keyboard": [[{"text": "Contacted", "callback_data": "fu:65:CONTACTED"}]]}

    def handler(request: httpx.Request) -> httpx.Response:
        captured_payload.update(request.read() and __import__("json").loads(request.content))
        return httpx.Response(200, json={"ok": True}, request=request)

    with httpx.Client(transport=httpx.MockTransport(handler)) as http_client:
        client = TelegramClient(
            TelegramSettings("test-token", "configured-chat"), http_client=http_client
        )
        client.send_message("Hello", reply_markup=markup)

    assert captured_payload["reply_markup"] == markup
    assert captured_payload["chat_id"] == "configured-chat"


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


def test_client_suppresses_http_request_logs_that_include_bot_token(
    caplog: pytest.LogCaptureFixture,
) -> None:
    token = "secret-token-that-must-not-be-logged"

    def handler(request: httpx.Request) -> httpx.Response:
        logging.getLogger("app.test").info("operation=sendMessage status=200")
        return httpx.Response(200, json={"ok": True}, request=request)

    caplog.set_level(logging.INFO)
    logging.getLogger("httpx").setLevel(logging.INFO)
    logging.getLogger("httpcore").setLevel(logging.INFO)
    with httpx.Client(transport=httpx.MockTransport(handler)) as http_client:
        client = TelegramClient(TelegramSettings(token, "123"), http_client=http_client)
        client.send_message("Hello")

    assert "operation=sendMessage status=200" in caplog.text
    assert token not in caplog.text
    assert "api.telegram.org/bot" not in caplog.text


def test_client_http_400_keeps_safe_telegram_diagnostics() -> None:
    token = "never-show-this-token"

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400,
            json={"ok": False, "description": "Bad Request: can't parse entities"},
            request=request,
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as http_client:
        client = TelegramClient(
            TelegramSettings(token, "configured-chat"), http_client=http_client
        )
        with pytest.raises(TelegramDeliveryError) as captured:
            client.send_message("broken")

    message = str(captured.value)
    assert "HTTP 400" in message
    assert "can't parse entities" in message
    assert token not in message


def test_client_sanitizes_token_from_telegram_error_description() -> None:
    token = "secret-token-that-must-not-be-in-errors"

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400,
            json={"ok": False, "description": f"Bad URL contained {token}"},
            request=request,
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as http_client:
        client = TelegramClient(
            TelegramSettings(token, "configured-chat"), http_client=http_client
        )
        with pytest.raises(TelegramDeliveryError) as captured:
            client.send_message("broken")

    message = str(captured.value)
    assert token not in message
    assert "[REDACTED]" in message


def test_client_timeout_is_sanitized() -> None:
    token = "never-show-this-token"

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("request included secret", request=request)

    with httpx.Client(transport=httpx.MockTransport(handler)) as http_client:
        client = TelegramClient(
            TelegramSettings(token, "configured-chat"), http_client=http_client
        )
        with pytest.raises(TelegramDeliveryError) as captured:
            client.send_message("payload")

    assert str(captured.value) == "Telegram request timed out."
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

    assert "🏠 NEW · WORTH REVIEWING" in message
    assert f"{listing.district}, {listing.city}" in message
    assert "Modern 3-room apartment" in message
    assert "899,000 PLN" in message
    assert "68 m² • 13,221 PLN/m²" in message
    assert "3 rooms" in message
    assert 'href="https://example.invalid/listing/123"' in message
    visible_text = re.sub(r"<[^>]+>", "", message)
    assert "https://example.invalid/listing/123" not in visible_text
    assert "🔎 View listing" in message
    assert "Source: Fixture Source" in message


def test_formatter_adds_neutral_market_context_when_available(
    listing_factory: Callable[..., PropertyListing],
) -> None:
    listing = listing_factory(price_pln=900_000, area_m2=100.0)

    message = TelegramMessageFormatter().format(
        monitoring_result(listing, market_context=market_context(listing))
    )

    assert "MARKET" in message
    assert "Area median: 12,000 PLN/m²" in message
    assert "Evidence: Medium" in message
    assert "Known-inventory comparison only; not a valuation." in message


def test_formatter_omits_market_context_safely_when_unavailable(
    listing_factory: Callable[..., PropertyListing],
) -> None:
    message = TelegramMessageFormatter().format(
        monitoring_result(listing_factory(), market_context=None)
    )

    assert "Market context" not in message


def test_price_drop_formatter_reuses_event_differences(
    listing_factory: Callable[..., PropertyListing],
) -> None:
    previous = listing_factory(price_pln=949_000)
    current = listing_factory(price_pln=899_000)

    message = TelegramMessageFormatter().format(
        monitoring_result(current, previous=previous)
    )

    assert "🏠 WORTH REVIEWING" in message
    assert "📉 949,000 → 899,000 PLN" in message
    assert "↓ 50,000 PLN (-5.27%)" in message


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
        monitoring_result(
            listing,
            decision=FilterDecision.REVIEW,
            reasons=["Parking is required but its availability is unknown."],
        )
    )

    assert "🏠 NEW · WORTH REVIEWING" in message
    assert f"📍 {listing.city}" in message
    assert "CHECK" in message
    assert "• Parking information unknown" in message
    assert "Parking: Unknown" not in message
    assert "Garden" not in message
    assert "Balcony" not in message
    assert "Terrace" not in message
    assert "Built:" not in message


def test_formatter_maps_multiple_existing_review_reasons(
    listing_factory: Callable[..., PropertyListing],
) -> None:
    listing = listing_factory(
        source="otodom",
        city="Mników",
        district=None,
        has_parking=None,
        has_garden=None,
    )
    reasons = [
        "Listing is outside the preferred city; the 15 km radius is not yet verified.",
        "Parking is required but its availability is unknown.",
    ]

    message = TelegramMessageFormatter().format(
        monitoring_result(
            listing,
            decision=FilterDecision.REVIEW,
            reasons=reasons,
        )
    )

    assert "• Outside Kraków — distance/value verification required" in message
    assert "• Parking information unknown" in message
    assert "Source: Otodom" in message


def test_match_message_has_no_review_section(
    listing_factory: Callable[..., PropertyListing],
) -> None:
    message = TelegramMessageFormatter().format(
        monitoring_result(listing_factory(), decision=FilterDecision.MATCH)
    )

    assert "🏠 NEW · WORTH REVIEWING" in message
    assert "Review reasons" not in message


def test_formatter_uses_buyer_fit_not_opportunity_tier_when_condition_unknown(
    listing_factory: Callable[..., PropertyListing],
) -> None:
    opportunity = OpportunityScore(
        84,
        OpportunityTier.HIGHLY_RECOMMENDED,
        ["Parking confirmed", "Garden confirmed", "Preferred Kraków area", "Built in 2020"],
        [],
    )
    message = TelegramMessageFormatter().format(
        monitoring_result(listing_factory(), opportunity=opportunity)
    )
    assert "🏠 NEW · WORTH REVIEWING · 60/100" in message
    assert "84/100" not in message
    assert "WHY IT FITS" in message
    assert "Condition unknown" in message


def test_formatter_adds_compact_buyer_fit_section(
    listing_factory: Callable[..., PropertyListing],
) -> None:
    listing = listing_factory(
        price_pln=760_000,
        area_m2=67.67,
        rooms=4,
        city="Rząska",
        district=None,
        has_parking=True,
        construction_year=2022,
    )
    opportunity = OpportunityScore(
        50,
        OpportunityTier.NORMAL,
        ["Parking confirmed", "Built in 2022"],
        ["Outside Kraków — value advantage not yet verified"],
    )

    message = TelegramMessageFormatter().format(
        monitoring_result(
            listing,
            decision=FilterDecision.REVIEW,
            reasons=[
                "Listing is outside the preferred city; "
                "the 15 km radius is not yet verified."
            ],
            opportunity=opportunity,
        )
    )

    assert "WHY IT FITS" in message
    assert "CHECK" in message
    assert "Buyer fit:" not in message
    assert "Tradeoffs:" not in message


def test_formatter_shows_low_priority_buyer_fit_for_major_work(
    listing_factory: Callable[..., PropertyListing],
) -> None:
    listing = listing_factory(
        title="Dom stan surowy zamknięty",
        city="Włosań",
        district=None,
        price_pln=890_000,
        area_m2=196.0,
        rooms=5,
        has_parking=None,
        construction_year=None,
    )
    opportunity = OpportunityScore(20, OpportunityTier.NORMAL, [], [])

    message = TelegramMessageFormatter().format(
        monitoring_result(
            listing,
            decision=FilterDecision.REVIEW,
            reasons=["Parking is required but its availability is unknown."],
            opportunity=opportunity,
        )
    )

    assert "🏠 NEW · LOW PRIORITY · 0/100" in message
    assert "CHECK" in message
    assert "Buyer fit:" not in message


def test_formatter_shows_same_reviewable_buyer_fit_across_opportunity_bands(
    listing_factory: Callable[..., PropertyListing],
) -> None:
    worth = OpportunityScore(72, OpportunityTier.WORTH_REVIEWING, ["Parking confirmed"], [])
    normal = OpportunityScore(64, OpportunityTier.NORMAL, ["Parking confirmed"], [])
    assert "🏠 NEW · WORTH REVIEWING · 60/100" in TelegramMessageFormatter().format(
        monitoring_result(listing_factory(), opportunity=worth)
    )
    normal_message = TelegramMessageFormatter().format(
        monitoring_result(listing_factory(), opportunity=normal)
    )
    assert "🏠 NEW · WORTH REVIEWING · 60/100" in normal_message
    assert "Opportunity score" not in normal_message


def test_formatter_escapes_listing_text_and_link_attributes(
    listing_factory: Callable[..., PropertyListing],
) -> None:
    url = "https://example.invalid/listing?id=1&source=alert"
    listing = listing_factory(
        title="Modern <home> & garden",
        district="Dębniki <South>",
        url=url,
    )

    message = TelegramMessageFormatter().format(monitoring_result(listing))

    assert "Modern &lt;home&gt; &amp; garden" in message
    assert "Dębniki &lt;South&gt;" in message
    assert f'href="{escape(url, quote=True)}"' in message


def test_formatter_omits_very_long_tracking_url_safely(
    listing_factory: Callable[..., PropertyListing],
) -> None:
    url = "https://clicks.alerts.otodom.pl/f/a/" + "x" * 900

    message = TelegramMessageFormatter().format(
        monitoring_result(listing_factory(url=url))
    )

    assert url not in message
    assert "Listing link unavailable" in message
    assert len(message) < 4096


def test_formatter_canonicalizes_embedded_otodom_tracking_target(
    listing_factory: Callable[..., PropertyListing],
) -> None:
    target = "https%3A%2F%2Fwww.otodom.pl%2Fpl%2Foferta%2Fhome-IDabc%3Futm_source%3Dalert"
    url = f"https://clicks.alerts.otodom.pl/f/a/token?url={target}"

    message = TelegramMessageFormatter().format(monitoring_result(listing_factory(url=url)))

    assert 'href="https://www.otodom.pl/pl/oferta/home-IDabc"' in message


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


@pytest.mark.parametrize(
    ("previous_price", "drop", "expected"),
    [
        (867_579, 81, False),
        (800_000, 3_000, False),
        (400_000, 2_000, False),
        (800_000, 3_999, False),
        (800_000, 4_000, True),
        (600_000, 3_000, True),
        (900_000, 4_500, True),
        (800_000, 5_000, True),
    ],
)
def test_price_drop_notification_requires_exact_meaningful_threshold(
    listing_factory: Callable[..., PropertyListing],
    previous_price: int,
    drop: int,
    expected: bool,
) -> None:
    previous = listing_factory(price_pln=previous_price)
    current = listing_factory(price_pln=previous_price - drop)

    outcome = NotificationPolicy().evaluate(
        monitoring_result(current, previous=previous)
    )

    assert outcome.should_notify is expected
    if not expected:
        assert "below the meaningful notification threshold" in outcome.skipped_reason
    assert detect_listing_event(current, previous).event_type is ListingEventType.PRICE_DROP


def test_new_event_is_not_affected_by_price_drop_threshold(
    listing_factory: Callable[..., PropertyListing],
) -> None:
    outcome = NotificationPolicy().evaluate(
        monitoring_result(listing_factory(price_pln=867_498))
    )

    assert outcome.should_notify is True


def _buyer_assessment(
    *,
    tier=RecommendationClass.WORTH_REVIEWING,
    score: int = 60,
    confidence=RecommendationConfidence.MEDIUM,
    location=BuyerLocationClass.KRAKOW,
    condition=PropertyCondition.UNKNOWN,
    value_compensation: bool = False,
) -> BuyerAssessment:
    return BuyerAssessment(
        personal_score=score,
        value_adjustment=0,
        confidence=confidence,
        ranking_score=score,
        recommendation_class=tier,
        detected_condition=condition,
        positives=(),
        cautions=(),
        location_class=location,
        value_compensation_applied=value_compensation,
    )


def _evaluate_with_assessment(
    monkeypatch: pytest.MonkeyPatch,
    result: MonitoringResult,
    assessment: BuyerAssessment,
):
    policy = NotificationPolicy()
    monkeypatch.setattr(policy._buyer_assessor, "assess", lambda *args: assessment)
    return policy.evaluate(result)


def test_strong_new_and_price_drop_still_notify(
    monkeypatch: pytest.MonkeyPatch,
    listing_factory: Callable[..., PropertyListing],
) -> None:
    current = listing_factory(street="Main Street")
    previous = current.model_copy(update={"price_pln": current.price_pln + 20_000})
    strong = _buyer_assessment(
        tier=RecommendationClass.STRONG_CANDIDATE,
        score=90,
        confidence=RecommendationConfidence.HIGH,
        condition=PropertyCondition.MODERN,
    )

    new_result = _evaluate_with_assessment(
        monkeypatch,
        monitoring_result(
            current,
            opportunity=OpportunityScore(
                85, OpportunityTier.HIGHLY_RECOMMENDED, [], []
            ),
        ),
        strong,
    )
    drop_result = _evaluate_with_assessment(
        monkeypatch,
        monitoring_result(
            current,
            previous=previous,
            opportunity=OpportunityScore(85, OpportunityTier.HIGHLY_RECOMMENDED, [], []),
        ),
        strong,
    )

    assert new_result.should_notify is True
    assert drop_result.should_notify is True


def test_worth_ready_to_contact_notifies(
    monkeypatch: pytest.MonkeyPatch,
    listing_factory: Callable[..., PropertyListing],
) -> None:
    listing = listing_factory(
        street="Lipowa 12",
        construction_year=2020,
        condition=PropertyCondition.MODERN,
        has_parking=True,
    )
    assessment = _buyer_assessment(
        score=60,
        confidence=RecommendationConfidence.HIGH,
        condition=PropertyCondition.MODERN,
    )

    outcome = _evaluate_with_assessment(
        monkeypatch,
        monitoring_result(
            listing, opportunity=OpportunityScore(70, OpportunityTier.WORTH_REVIEWING, [], [])
        ),
        assessment,
    )

    assert outcome.should_notify is True


def test_worth_ready_to_contact_below_score_floor_stays_silent(
    monkeypatch: pytest.MonkeyPatch,
    listing_factory: Callable[..., PropertyListing],
) -> None:
    listing = listing_factory(
        street="Lipowa 12",
        construction_year=2020,
        condition=PropertyCondition.MODERN,
        has_parking=True,
    )
    assessment = _buyer_assessment(
        score=49,
        confidence=RecommendationConfidence.HIGH,
        condition=PropertyCondition.MODERN,
    )
    result = monitoring_result(
        listing, opportunity=OpportunityScore(70, OpportunityTier.WORTH_REVIEWING, [], [])
    )

    outcome = _evaluate_with_assessment(monkeypatch, result, assessment)

    assert outcome.should_notify is False
    assert "below the 60-point alert floor" in outcome.skipped_reason
    assert assessment.recommendation_class is RecommendationClass.WORTH_REVIEWING
    assert result.opportunity_score.tier is OpportunityTier.WORTH_REVIEWING


def test_worth_needs_info_can_notify_with_multiple_strong_signals(
    monkeypatch: pytest.MonkeyPatch,
    listing_factory: Callable[..., PropertyListing],
) -> None:
    listing = listing_factory(
        street=None,
        construction_year=2020,
        condition=PropertyCondition.MODERN,
        has_parking=True,
        area_m2=75,
        rooms=3,
    )
    assessment = _buyer_assessment(
        score=71,
        confidence=RecommendationConfidence.HIGH,
        condition=PropertyCondition.MODERN,
    )

    outcome = _evaluate_with_assessment(
        monkeypatch,
        monitoring_result(
            listing, opportunity=OpportunityScore(71, OpportunityTier.WORTH_REVIEWING, [], [])
        ),
        assessment,
    )

    assert outcome.should_notify is True


def test_worth_needs_info_can_notify_with_strong_supported_market_value(
    monkeypatch: pytest.MonkeyPatch,
    listing_factory: Callable[..., PropertyListing],
) -> None:
    listing = listing_factory(
        street=None,
        construction_year=2020,
        condition=PropertyCondition.MODERN,
        has_parking=True,
        area_m2=75,
        rooms=3,
    )
    context = ListingMarketContext(
        listing_id=1,
        property_type=listing.property_type,
        listing_price_per_m2=10_000,
        benchmark_scope_type=BenchmarkScope.CITY,
        benchmark_scope_label="Kraków",
        benchmark_sample_size=20,
        benchmark_median_price_per_m2=12_000,
        benchmark_mean_price_per_m2=12_000,
        delta_pln_per_m2=-2_000,
        delta_percent=-16.7,
        relative_label=RelativeLabel.LOWER_THAN_KNOWN_MEDIAN,
        evidence_quality=EvidenceQuality.HIGH,
    )
    assessment = _buyer_assessment(
        score=66,
        confidence=RecommendationConfidence.MEDIUM,
        condition=PropertyCondition.MODERN,
        location=BuyerLocationClass.NEAR_KRAKOW,
    )

    outcome = _evaluate_with_assessment(
        monkeypatch,
        monitoring_result(
            listing,
            opportunity=OpportunityScore(71, OpportunityTier.WORTH_REVIEWING, [], []),
            market_context=context,
        ),
        assessment,
    )

    assert outcome.should_notify is True


def test_incomplete_low_end_worth_is_silent_but_remains_persistable(
    monkeypatch: pytest.MonkeyPatch,
    listing_factory: Callable[..., PropertyListing],
) -> None:
    listing = listing_factory(
        street=None,
        construction_year=None,
        condition=None,
        has_parking=None,
        area_m2=60.1,
    )
    result = monitoring_result(
        listing, opportunity=OpportunityScore(65, OpportunityTier.WORTH_REVIEWING, [], [])
    )
    assessment = _buyer_assessment(
        score=53, confidence=RecommendationConfidence.LOW
    )

    outcome = _evaluate_with_assessment(monkeypatch, result, assessment)

    assert outcome.should_notify is False
    assert "retained in inventory" in outcome.skipped_reason
    assert result.persistence_skipped is False
    assert result.opportunity_score.tier is OpportunityTier.WORTH_REVIEWING
    assert assessment.recommendation_class is RecommendationClass.WORTH_REVIEWING


def test_parking_unknown_reduces_worth_urgency_not_filter_eligibility(
    monkeypatch: pytest.MonkeyPatch,
    listing_factory: Callable[..., PropertyListing],
) -> None:
    listing = listing_factory(has_parking=None, street=None)
    result = monitoring_result(
        listing, opportunity=OpportunityScore(70, OpportunityTier.WORTH_REVIEWING, [], [])
    )
    assessment = _buyer_assessment(score=68, confidence=RecommendationConfidence.LOW)

    outcome = _evaluate_with_assessment(monkeypatch, result, assessment)

    assert result.filter_result.decision is FilterDecision.MATCH
    assert outcome.should_notify is False
    assert "more buyer-critical information" in outcome.skipped_reason


@pytest.mark.parametrize("value_compensation", [False, True])
def test_outside_target_worth_requires_existing_value_compensation(
    monkeypatch: pytest.MonkeyPatch,
    listing_factory: Callable[..., PropertyListing],
    value_compensation: bool,
) -> None:
    listing = listing_factory(city="Myślenice", street="Rynek 1")
    assessment = _buyer_assessment(
        score=73,
        confidence=RecommendationConfidence.HIGH,
        condition=PropertyCondition.MODERN,
        location=BuyerLocationClass.OUTSIDE_TARGET_AREA,
        value_compensation=value_compensation,
    )
    result = monitoring_result(
        listing, opportunity=OpportunityScore(73, OpportunityTier.WORTH_REVIEWING, [], [])
    )

    outcome = _evaluate_with_assessment(monkeypatch, result, assessment)

    assert outcome.should_notify is value_compensation


def test_unknown_location_does_not_automatically_reject_ready_worth(
    monkeypatch: pytest.MonkeyPatch,
    listing_factory: Callable[..., PropertyListing],
) -> None:
    listing = listing_factory(street="Main Street", construction_year=2020, has_parking=True)
    assessment = _buyer_assessment(
        score=61,
        confidence=RecommendationConfidence.MEDIUM,
        condition=PropertyCondition.MODERN,
        location=BuyerLocationClass.UNKNOWN,
    )
    result = monitoring_result(
        listing, opportunity=OpportunityScore(68, OpportunityTier.WORTH_REVIEWING, [], [])
    )

    assert _evaluate_with_assessment(monkeypatch, result, assessment).should_notify is True


def test_price_drop_can_alert_worth_when_current_facts_pass_gate(
    monkeypatch: pytest.MonkeyPatch,
    listing_factory: Callable[..., PropertyListing],
) -> None:
    current = listing_factory(
        street="Lipowa 12",
        construction_year=2020,
        condition=PropertyCondition.MODERN,
        has_parking=True,
    )
    previous = current.model_copy(update={"price_pln": current.price_pln + 25_000})
    assessment = _buyer_assessment(
        score=66,
        confidence=RecommendationConfidence.HIGH,
        condition=PropertyCondition.MODERN,
    )
    result = monitoring_result(
        current,
        previous=previous,
        opportunity=OpportunityScore(71, OpportunityTier.WORTH_REVIEWING, [], []),
    )

    outcome = _evaluate_with_assessment(monkeypatch, result, assessment)

    assert result.listing_event.event_type is ListingEventType.PRICE_DROP
    assert outcome.should_notify is True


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

    preview_main([])
    output = capsys.readouterr().out

    assert "=== NEW ALERT PREVIEW ===" in output
    assert "🏠 NEW · WORTH REVIEWING" in output
    assert "=== PRICE DROP ALERT PREVIEW ===" in output
    assert "🏠 WORTH REVIEWING" in output


def test_persisted_preview_default_sends_nothing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    listing_factory: Callable[..., PropertyListing],
    capsys: pytest.CaptureFixture[str],
) -> None:
    database_path, _ = _preview_database(tmp_path, listing_factory())
    monkeypatch.setattr(telegram_preview, "_DATABASE_PATH", database_path)

    def fail_client(*args: object, **kwargs: object) -> None:
        raise AssertionError("Preview attempted to send Telegram")

    monkeypatch.setattr(telegram_preview, "TelegramClient", fail_client)

    preview_main(["--persisted"])

    output = capsys.readouterr().out
    assert "=== PERSISTED LISTING 1 ===" in output
    assert "[TEST MESSAGE]" not in output


def test_persisted_preview_uses_effective_manual_facts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    listing_factory: Callable[..., PropertyListing],
    capsys: pytest.CaptureFixture[str],
) -> None:
    database_path, factory = _preview_database(
        tmp_path,
        listing_factory(
            condition=None,
            has_garden=None,
            has_balcony=None,
            has_terrace=None,
            has_parking=None,
        ),
    )
    listing_id = _only_listing_id(factory)
    now = datetime.now(UTC)
    with factory.begin() as session:
        session.add(
            ManualListingEnrichment(
                listing_id=listing_id,
                parking_status="confirmed",
                construction_year=2026,
                condition="developer_standard",
                floor=0,
                elevator=True,
                balcony=True,
                terrace=True,
                garden=True,
                garden_legal_status="unknown",
                verified_at=now,
                updated_at=now,
            )
        )
    monkeypatch.setattr(telegram_preview, "_DATABASE_PATH", database_path)

    preview_main(["--persisted", "--listing-id", str(listing_id)])

    output = capsys.readouterr().out
    assert "🏠 WORTH REVIEWING" in output
    assert "🏗️ Developer standard" in output
    assert "🌿 Garden ✅" in output
    assert "🌇 Balcony ✅" in output
    assert "🏡 Terrace ✅" in output
    assert "🛗 Elevator ✅" in output
    assert "Condition unknown" not in output
    assert "Outdoor-space information unknown" not in output
    assert "Developer standard — interior finishing required" not in output
    assert "• Interior finishing required" in output
    assert "🚗 Parking ✅ · 🏢 Floor 0\n🛗 Elevator ✅ · 🌿 Garden ✅" in output


@pytest.mark.parametrize(
    ("parking", "decision", "expected"),
    [
        (True, FilterDecision.MATCH, "🚗 Parking ✅"),
        (False, FilterDecision.MATCH, "🚗 Parking ❌"),
        (None, FilterDecision.REVIEW, "🚗 Parking ❔"),
    ],
)
def test_fact_strip_uses_human_readable_parking_state(
    listing_factory: Callable[..., PropertyListing],
    parking: bool | None,
    decision: FilterDecision,
    expected: str,
) -> None:
    message = TelegramMessageFormatter().format(
        monitoring_result(listing_factory(has_parking=parking), decision=decision)
    )

    assert expected in message


def test_send_test_requires_listing_id() -> None:
    with pytest.raises(SystemExit):
        preview_main(["--persisted", "--send-test"])


def test_send_test_sends_one_non_actionable_persisted_message_without_db_mutation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    listing_factory: Callable[..., PropertyListing],
    capsys: pytest.CaptureFixture[str],
) -> None:
    database_path, factory = _preview_database(tmp_path, listing_factory())
    listing_id = _only_listing_id(factory)
    before = _preview_table_counts(factory)
    sent: list[tuple[str, dict[str, object] | None]] = []

    class FakeTelegramClient:
        def __init__(self, settings: TelegramSettings) -> None:
            assert settings.bot_token == "fake-token"

        def send_message(
            self, text: str, *, reply_markup: dict[str, object] | None = None
        ) -> None:
            sent.append((text, reply_markup))

    monkeypatch.setattr(telegram_preview, "_DATABASE_PATH", database_path)
    monkeypatch.setattr(telegram_preview, "TelegramClient", FakeTelegramClient)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "fake-token")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "123")

    preview_main(["--persisted", "--listing-id", str(listing_id), "--send-test"])

    assert len(sent) == 1
    message, reply_markup = sent[0]
    assert message.startswith("[TEST MESSAGE]\n🏠 WORTH REVIEWING")
    assert "NEW" not in message.splitlines()[0]
    assert "PRICE DROP" not in message
    assert reply_markup is None  # Test buttons must not mutate actual buyer follow-up state.
    assert _preview_table_counts(factory) == before
    assert f"Sent Telegram test message for listing ID {listing_id}." in capsys.readouterr().out


def _preview_database(
    tmp_path: Path, listing: PropertyListing
) -> tuple[Path, sessionmaker]:
    database_path = tmp_path / "preview.db"
    engine = create_database_engine(f"sqlite:///{database_path}")
    initialize_database(engine)
    factory = sessionmaker(engine, expire_on_commit=False)
    ListingRepository(factory).upsert_observation(listing)
    engine.dispose()
    return database_path, factory


def _only_listing_id(factory: sessionmaker) -> int:
    with factory() as session:
        listing_id = session.scalar(select(ListingRecord.id))
    assert listing_id is not None
    return listing_id


def _preview_table_counts(factory: sessionmaker) -> tuple[int, int, int, int, int]:
    with factory() as session:
        return (
            session.scalar(select(func.count()).select_from(ListingRecord)),
            session.scalar(select(func.count()).select_from(PriceHistoryRecord)),
            session.scalar(select(func.count()).select_from(NotificationOutboxRecord)),
            session.scalar(select(func.count()).select_from(BuyerPropertyFollowup)),
            session.scalar(select(func.count()).select_from(PropertyCluster)),
        )
