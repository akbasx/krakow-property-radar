"""Weak market evidence stays analytical data, not precise Telegram valuation text."""

import hashlib
from dataclasses import asdict
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy.orm import sessionmaker

from app.analytics import BenchmarkScope, EvidenceQuality, ListingMarketContext
from app.analytics.market_benchmark import classify_relative_difference
from app.config_loader import load_search_profile
from app.database import ListingRepository, create_database_engine, initialize_database
from app.events import detect_listing_event
from app.filters import HardFilterEngine
from app.models.property_listing import PropertyCondition
from app.monitoring.service import MonitoringResult
from app.recommendations.formatter import format_recommendation
from app.recommendations.service import Candidate
from app.scoring import BuyerAssessmentService, OpportunityScorer
from app.sources import MockSourceAdapter
from app.telegram import (
    TelegramClient,
    TelegramMessageFormatter,
    TelegramNotificationService,
    preview,
)
from app.telegram.policy import NotificationPolicy
from app.telegram.presentation import compact_market_context_lines


@pytest.fixture
def listing():
    return MockSourceAdapter().fetch_listings()[0].model_copy(update={
        "price_pln": 650_000, "area_m2": 80.0, "construction_year": 2026,
        "condition": PropertyCondition.MODERN, "has_parking": True,
        "has_garden": True, "district": "Dębniki",
    })


def context(listing, quality=EvidenceQuality.LOW, delta=-63.8):
    median = listing.price_per_m2_pln / (1 + delta / 100)
    return ListingMarketContext(
        listing_id=1, property_type=listing.property_type,
        listing_price_per_m2=listing.price_per_m2_pln,
        benchmark_scope_type=BenchmarkScope.DISTRICT,
        benchmark_scope_label="Dębniki, Kraków", benchmark_sample_size=5,
        benchmark_median_price_per_m2=median, benchmark_mean_price_per_m2=median,
        delta_pln_per_m2=listing.price_per_m2_pln - median, delta_percent=delta,
        relative_label=classify_relative_difference(delta), evidence_quality=quality,
    )


def monitoring(listing, market, *, price_drop=False):
    profile = load_search_profile("config/search_profile.yaml")
    filtered = HardFilterEngine(profile).evaluate(listing)
    opportunity = OpportunityScorer(profile).score(listing, filtered)
    previous = listing.model_copy(update={"price_pln": 675_000}) if price_drop else None
    return MonitoringResult(
        listing, filtered, detect_listing_event(listing, previous), False, None,
        opportunity, market_context=market,
    )


def recommendation(result):
    assessment = BuyerAssessmentService().assess(
        result.listing, result.filter_result, result.opportunity_score, result.market_context
    )
    return Candidate(
        result.listing, result.opportunity_score, result.filter_result.decision,
        datetime.now(UTC), market_context=result.market_context, buyer_assessment=assessment,
    )


@pytest.mark.parametrize("delta", [-82.7, -63.8, -47.5, -0.2, 0.0, 63.8])
def test_low_evidence_hides_all_percentage_directions_without_mutating_context(listing, delta):
    market = context(listing, delta=delta)
    original = asdict(market)
    result = monitoring(listing, market)
    for text in (
        TelegramMessageFormatter().format(result),
        format_recommendation(recommendation(result)),
    ):
        assert "Market context: insufficient local evidence" in text
        assert "Evidence: Low" in text
        assert "%" not in text
        assert "Area median:" not in text
        assert "below known inventory" not in text
        assert "above known inventory" not in text
    assert asdict(market) == original


@pytest.mark.parametrize("quality", [EvidenceQuality.MEDIUM, EvidenceQuality.HIGH])
@pytest.mark.parametrize("delta", [-12.4, 3.2])
def test_stronger_evidence_keeps_existing_known_inventory_lines(listing, quality, delta):
    market = context(listing, quality, delta)
    expected = [
        "📊 MARKET",
        f"{market.listing_price_per_m2:,.0f} PLN/m²",
        f"Area median: {market.benchmark_median_price_per_m2:,.0f} PLN/m²",
        f"≈ {abs(delta):.1f}% {'below' if delta < 0 else 'above'} known inventory",
        f"Evidence: {quality.value.title()}",
        market.caveat,
    ]
    assert compact_market_context_lines(market) == expected
    result = monitoring(listing, market)
    assert "\n".join(expected) in TelegramMessageFormatter().format(result)
    assert "\n\n".join(expected) in format_recommendation(recommendation(result))


def test_missing_context_preserves_existing_market_section_omission(listing):
    result = monitoring(listing, None)
    assert compact_market_context_lines(None) == []
    assert "MARKET" not in TelegramMessageFormatter().format(result)
    assert "MARKET" not in format_recommendation(recommendation(result))
    assert "insufficient local evidence" not in TelegramMessageFormatter().format(result)


@pytest.mark.parametrize("price_drop", [False, True])
@pytest.mark.parametrize("quality", list(EvidenceQuality))
def test_only_market_section_changes_and_all_decision_data_stays_intact(
    listing, price_drop, quality
):
    market = context(listing, quality)
    result = monitoring(listing, market, price_drop=price_drop)
    profile = load_search_profile("config/search_profile.yaml")
    assessor = BuyerAssessmentService(profile)
    policy = NotificationPolicy(profile)
    before_assessment = assessor.assess(
        listing, result.filter_result, result.opportunity_score, market
    )
    before_score = asdict(result.opportunity_score)
    before_context = asdict(market)
    before_decision = policy.evaluate(result)

    class LegacyFormatter(TelegramMessageFormatter):
        @staticmethod
        def _market_context_section(result):
            value = result.market_context
            return "\n".join([
                "📊 MARKET", f"{value.listing_price_per_m2:,.0f} PLN/m²",
                f"Area median: {value.benchmark_median_price_per_m2:,.0f} PLN/m²",
                f"≈ {abs(value.delta_percent):.1f}% below known inventory",
                f"Evidence: {value.evidence_quality.value.title()}", value.caveat,
            ])

    old_text = LegacyFormatter().format(result)
    new_text = TelegramMessageFormatter().format(result)
    old_sections = [
        section for section in old_text.split("\n\n") if not section.startswith("📊 MARKET")
    ]
    assert old_sections == [
        section for section in new_text.split("\n\n") if not section.startswith("📊 MARKET")
    ]
    if quality is not EvidenceQuality.LOW:
        assert old_text == new_text
    assert asdict(result.opportunity_score) == before_score
    assert asdict(market) == before_context
    assert assessor.assess(
        listing, result.filter_result, result.opportunity_score, market
    ) == before_assessment  # Includes buyer ranking and tier.
    assert policy.evaluate(result) == before_decision


def test_persisted_and_safe_test_preview_share_low_evidence_rule_without_send(
    tmp_path, listing, monkeypatch, capsys
):
    path = tmp_path / "preview.db"
    engine = create_database_engine(f"sqlite:///{path}")
    initialize_database(engine)
    repository = ListingRepository(sessionmaker(engine, expire_on_commit=False))
    repository.upsert_observation(listing)
    market = context(listing)
    monkeypatch.setattr(preview, "_DATABASE_PATH", path)
    monkeypatch.setattr(preview, "build_market_context_service", lambda *args: SimpleNamespace(
        evaluate=lambda *args: market
    ))

    def forbidden(*args, **kwargs):
        pytest.fail("Preview attempted a Telegram send")

    monkeypatch.setattr(TelegramClient, "send_message", forbidden)
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    preview.main(["--persisted", "--listing-id", "1"])
    persisted = capsys.readouterr().out
    assert "[TEST MESSAGE]" in persisted
    assert "Market context: insufficient local evidence" in persisted
    assert "%" not in persisted
    safe_test = preview._render_persisted_test_message(repository, listing)
    production_result = monitoring(listing, market)
    prepared = TelegramNotificationService(dry_run=True).notify(production_result)
    assert prepared.sent is False
    assert "\n".join(compact_market_context_lines(market)) in safe_test
    assert "\n".join(compact_market_context_lines(market)) in prepared.rendered_message
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before
    engine.dispose()
