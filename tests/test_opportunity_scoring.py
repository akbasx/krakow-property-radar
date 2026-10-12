"""Focused tests for deterministic profile-relative opportunity scoring."""

from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.config_loader import load_search_profile
from app.filters import FilterDecision, FilterResult
from app.location_classification import BuyerLocationClass, classify_buyer_location
from app.models.property_listing import PropertyListing
from app.scoring import (
    DEFAULT_SHORTLIST_THRESHOLD,
    BuyerAssessmentService,
    OpportunityScorer,
    OpportunityTier,
    tier_for_score,
)
from app.sources import MockSourceAdapter

PROJECT_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def listing_factory() -> Callable[..., PropertyListing]:
    baseline = MockSourceAdapter().fetch_listings()[0]

    def create(**changes: Any) -> PropertyListing:
        data = baseline.model_dump(exclude={"price_per_m2_pln"})
        data.update(changes)
        return PropertyListing.model_validate(data)

    return create


@pytest.fixture
def scorer() -> OpportunityScorer:
    return OpportunityScorer(load_search_profile(PROJECT_ROOT / "config/search_profile.yaml"))


def score(scorer: OpportunityScorer, listing: PropertyListing):
    return scorer.score(listing, FilterResult(FilterDecision.MATCH, listing, []))


def test_reject_is_never_scored(
    scorer: OpportunityScorer, listing_factory: Callable[..., PropertyListing]
) -> None:
    listing = listing_factory()
    with pytest.raises(ValueError, match="Rejected"):
        scorer.score(listing, FilterResult(FilterDecision.REJECT, listing, []))


def test_score_is_bounded_and_deterministic(
    scorer: OpportunityScorer, listing_factory: Callable[..., PropertyListing]
) -> None:
    listing = listing_factory(price_pln=500_000, area_m2=500.0, construction_year=2024)
    first = score(scorer, listing)
    assert first == score(scorer, listing)
    assert 0 <= first.score <= 100


def test_unknown_fields_require_review_and_confirmed_features_add_points(
    scorer: OpportunityScorer, listing_factory: Callable[..., PropertyListing]
) -> None:
    unknown = listing_factory(
        has_parking=None,
        has_garden=None,
        has_balcony=None,
        has_terrace=None,
        construction_year=None,
        condition=None,
    )
    parking = unknown.model_copy(update={"has_parking": True})
    garden = unknown.model_copy(update={"has_garden": True})

    unknown_score = score(scorer, unknown)
    assert score(scorer, parking).score > unknown_score.score
    assert score(scorer, garden).score > unknown_score.score
    assert "Parking information unknown" in unknown_score.cautions
    assert "Construction year unknown" in unknown_score.cautions


def test_area_has_diminishing_returns_and_price_headroom_is_safe(
    scorer: OpportunityScorer, listing_factory: Callable[..., PropertyListing]
) -> None:
    minimum = score(scorer, listing_factory(area_m2=60.0, price_pln=900_000)).score
    medium = score(scorer, listing_factory(area_m2=80.0, price_pln=900_000)).score
    large = score(scorer, listing_factory(area_m2=100.0, price_pln=900_000)).score
    cheaper = score(scorer, listing_factory(area_m2=60.0, price_pln=700_000))

    assert medium > minimum
    assert large > medium
    assert (large - medium) < (medium - minimum)
    assert cheaper.score > minimum
    assert any("below budget cap" in reason for reason in cheaper.reasons)


def test_preferred_krakow_area_gets_preference(
    scorer: OpportunityScorer, listing_factory: Callable[..., PropertyListing]
) -> None:
    other = score(scorer, listing_factory(district="Krowodrza"))
    preferred = score(scorer, listing_factory(district="Dębniki"))
    assert preferred.score > other.score
    assert "Preferred Kraków area" in preferred.reasons


def test_outside_city_uncertainty_and_area_alone_cannot_reach_top_tier(
    scorer: OpportunityScorer, listing_factory: Callable[..., PropertyListing]
) -> None:
    listing = listing_factory(
        city="Myślenice",
        district=None,
        price_pln=900_000,
        area_m2=500.0,
        has_parking=None,
        has_garden=None,
        construction_year=None,
    )
    result = score(scorer, listing)
    assert result.tier is not OpportunityTier.HIGHLY_RECOMMENDED
    assert result.score <= 79
    assert any("Outside Kraków" in caution for caution in result.cautions)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (80, OpportunityTier.HIGHLY_RECOMMENDED),
        (100, OpportunityTier.HIGHLY_RECOMMENDED),
        (65, OpportunityTier.WORTH_REVIEWING),
        (79, OpportunityTier.WORTH_REVIEWING),
        (0, OpportunityTier.NORMAL),
        (64, OpportunityTier.NORMAL),
    ],
)
def test_tier_thresholds(value: int, expected: OpportunityTier) -> None:
    assert tier_for_score(value) is expected


def test_shortlist_threshold_is_65() -> None:
    assert DEFAULT_SHORTLIST_THRESHOLD == 65


def test_verified_parking_outranks_unknown_through_confidence(
    scorer: OpportunityScorer, listing_factory: Callable[..., PropertyListing]
) -> None:
    assessor = BuyerAssessmentService()
    known = listing_factory(has_parking=True, construction_year=2020)
    unknown = known.model_copy(update={"has_parking": None})
    known_result = assessor.assess(
        known, FilterResult(FilterDecision.MATCH, known, []), score(scorer, known), None
    )
    unknown_result = assessor.assess(
        unknown,
        FilterResult(FilterDecision.REVIEW, unknown, []),
        score(scorer, unknown),
        None,
    )

    assert known_result.ranking_score > unknown_result.ranking_score
    assert unknown_result.confidence.value == "LOW"


def test_known_renovation_need_reduces_score_without_penalizing_unknown(
    scorer: OpportunityScorer, listing_factory: Callable[..., PropertyListing]
) -> None:
    from app.models.property_listing import PropertyCondition

    unknown = listing_factory(condition=None)
    needs_renovation = unknown.model_copy(
        update={"condition": PropertyCondition.NEEDS_RENOVATION}
    )

    assert score(scorer, needs_renovation).score < score(scorer, unknown).score
    assert "Major renovation required" in score(scorer, needs_renovation).cautions


def test_missing_year_reduces_confidence_not_personal_fit(
    scorer: OpportunityScorer, listing_factory: Callable[..., PropertyListing]
) -> None:
    assessor = BuyerAssessmentService()
    known = listing_factory(has_parking=True, construction_year=2020, condition=None)
    missing = known.model_copy(update={"construction_year": None})
    known_assessment = assessor.assess(
        known, FilterResult(FilterDecision.MATCH, known, []), score(scorer, known), None
    )
    missing_assessment = assessor.assess(
        missing,
        FilterResult(FilterDecision.MATCH, missing, []),
        score(scorer, missing),
        None,
    )

    assert missing_assessment.personal_score < known_assessment.personal_score
    assert "Construction year unknown" in missing_assessment.cautions
    assert missing_assessment.confidence.value == "MEDIUM"


def test_market_context_is_a_modest_tiebreaker_only(
    listing_factory: Callable[..., PropertyListing]
) -> None:
    from app.analytics.market_benchmark import EvidenceQuality, RelativeLabel
    from app.scoring import OpportunityScore, OpportunityTier

    assessor = BuyerAssessmentService()
    listing = listing_factory(has_parking=True, construction_year=2020, condition=None)
    opportunity = OpportunityScore(60, OpportunityTier.NORMAL, [], [])
    context = SimpleNamespace(
        evidence_quality=EvidenceQuality.MEDIUM,
        relative_label=RelativeLabel.LOWER_THAN_KNOWN_MEDIAN,
    )
    assessment = assessor.assess(
        listing, FilterResult(FilterDecision.MATCH, listing, []), opportunity, context
    )

    assert assessment.value_adjustment == 4
    without_context = assessor.assess(
        listing, FilterResult(FilterDecision.MATCH, listing, []), opportunity, None
    )
    assert assessment.ranking_score == without_context.ranking_score + 4


def test_cheap_low_confidence_fit_cannot_outrank_verified_strong_fit(
    listing_factory: Callable[..., PropertyListing]
) -> None:
    from app.scoring import OpportunityScore, OpportunityTier

    assessor = BuyerAssessmentService()
    verified = listing_factory(has_parking=True, construction_year=2020, condition=None)
    unknown = verified.model_copy(update={"has_parking": None})
    verified_assessment = assessor.assess(
        verified,
        FilterResult(FilterDecision.MATCH, verified, []),
        OpportunityScore(68, OpportunityTier.WORTH_REVIEWING, [], []),
        None,
    )
    unknown_assessment = assessor.assess(
        unknown,
        FilterResult(FilterDecision.REVIEW, unknown, []),
        OpportunityScore(70, OpportunityTier.WORTH_REVIEWING, [], []),
        None,
    )

    assert verified_assessment.ranking_score > unknown_assessment.ranking_score


def test_major_work_condition_remains_low_priority_despite_large_area(
    scorer: OpportunityScorer, listing_factory: Callable[..., PropertyListing]
) -> None:
    assessor = BuyerAssessmentService()
    listing = listing_factory(
        title="Dom stan surowy zamknięty",
        city="Włosań",
        district=None,
        price_pln=890_000,
        area_m2=196.0,
        rooms=5,
        has_parking=None,
        construction_year=None,
        condition=None,
    )
    filtered = FilterResult(FilterDecision.REVIEW, listing, [])
    assessment = assessor.assess(listing, filtered, score(scorer, listing), None)

    assert assessment.detected_condition.value == "needs_renovation"
    assert assessment.recommendation_class.value == "LOW_PRIORITY"
    assert "Major renovation/completion required" in assessment.cautions


def test_near_krakow_is_acceptable_and_can_remain_strong(
    scorer: OpportunityScorer, listing_factory: Callable[..., PropertyListing]
) -> None:
    assessor = BuyerAssessmentService()
    listing = listing_factory(
        city="Rząska",
        district=None,
        price_pln=700_000,
        area_m2=80.0,
        rooms=4,
        has_parking=True,
        construction_year=2022,
        condition="modern",
    )
    filtered = FilterResult(FilterDecision.REVIEW, listing, [])
    assessment = assessor.assess(listing, filtered, score(scorer, listing), None)

    assert assessment.ranking_score >= 75
    assert assessment.recommendation_class.value == "STRONG_CANDIDATE"
    assert assessment.location_class is BuyerLocationClass.NEAR_KRAKOW
    assert assessment.location_penalty == 0
    assert "Near Kraków (approximate locality band)" in assessment.positives


@pytest.mark.parametrize(
    ("city", "expected"),
    [
        ("Kraków", BuyerLocationClass.KRAKOW),
        ("Rząska", BuyerLocationClass.NEAR_KRAKOW),
        ("Wieliczka", BuyerLocationClass.NEAR_KRAKOW),
        ("Libertów", BuyerLocationClass.NEAR_KRAKOW),
        ("Radwanowice", BuyerLocationClass.OUTSIDE_TARGET_AREA),
        ("Gorzków", BuyerLocationClass.OUTSIDE_TARGET_AREA),
        ("Kłaj", BuyerLocationClass.OUTSIDE_TARGET_AREA),
        ("Myślenice", BuyerLocationClass.OUTSIDE_TARGET_AREA),
        ("Mników", BuyerLocationClass.OUTSIDE_TARGET_AREA),
        ("Osieczany", BuyerLocationClass.UNKNOWN),
        ("unmapped locality", BuyerLocationClass.UNKNOWN),
    ],
)
def test_project_locality_bands_are_explicit_and_conservative(city, expected) -> None:
    assert classify_buyer_location(city, "Kraków").category is expected


def test_krakow_locality_map_is_not_reused_for_another_profile_city() -> None:
    assert classify_buyer_location("Wieliczka", "Warszawa").category is BuyerLocationClass.UNKNOWN


def test_krakow_and_preferred_district_keep_existing_location_benefit(
    scorer: OpportunityScorer, listing_factory: Callable[..., PropertyListing]
) -> None:
    assessor = BuyerAssessmentService(scorer.profile)
    listing = listing_factory(city="Kraków", district="Dębniki", has_parking=True)
    result = score(scorer, listing)
    assessment = assessor.assess(
        listing,
        FilterResult(FilterDecision.MATCH, listing, []),
        result,
        None,
    )

    assert assessment.location_class is BuyerLocationClass.KRAKOW
    assert assessment.location_penalty == 0
    assert "Preferred Kraków area" in result.reasons
    assert "Preferred Kraków area" in assessment.positives
    # Location preference alone does not establish a move-in-ready top candidate.
    assert assessment.recommendation_class.value == "WORTH_REVIEWING"


def test_outside_low_market_evidence_cannot_be_compensated_by_price_and_area(
    scorer: OpportunityScorer, listing_factory: Callable[..., PropertyListing]
) -> None:
    from app.analytics.market_benchmark import EvidenceQuality, RelativeLabel
    from app.models.property_listing import PropertyCondition

    listing = listing_factory(
        city="Myślenice",
        price_pln=300_000,
        area_m2=200.0,
        has_parking=True,
        has_garden=True,
        construction_year=2025,
        condition=PropertyCondition.MODERN,
    )
    context = SimpleNamespace(
        evidence_quality=EvidenceQuality.LOW,
        relative_label=RelativeLabel.LOWER_THAN_KNOWN_MEDIAN,
        sensitivity_material=False,
    )
    assessment = BuyerAssessmentService(scorer.profile).assess(
        listing,
        FilterResult(FilterDecision.REVIEW, listing, []),
        score(scorer, listing),
        context,
    )

    assert assessment.location_penalty == 15
    assert assessment.value_compensation_applied is False
    assert assessment.recommendation_class.value == "LOW_PRIORITY"


def test_high_local_market_evidence_and_two_fit_signals_allow_review_not_strong(
    scorer: OpportunityScorer, listing_factory: Callable[..., PropertyListing]
) -> None:
    from app.analytics.market_benchmark import EvidenceQuality, RelativeLabel
    from app.models.property_listing import PropertyCondition

    listing = listing_factory(
        city="Myślenice",
        price_pln=300_000,
        area_m2=200.0,
        has_parking=True,
        has_garden=True,
        construction_year=2025,
        condition=PropertyCondition.MODERN,
    )
    context = SimpleNamespace(
        evidence_quality=EvidenceQuality.HIGH,
        relative_label=RelativeLabel.LOWER_THAN_KNOWN_MEDIAN,
        sensitivity_material=False,
    )
    assessment = BuyerAssessmentService(scorer.profile).assess(
        listing,
        FilterResult(FilterDecision.REVIEW, listing, []),
        score(scorer, listing),
        context,
    )

    assert assessment.value_compensation_applied is True
    assert assessment.recommendation_class.value == "WORTH_REVIEWING"

    context.sensitivity_material = True
    sensitive_assessment = BuyerAssessmentService(scorer.profile).assess(
        listing,
        FilterResult(FilterDecision.REVIEW, listing, []),
        score(scorer, listing),
        context,
    )
    assert sensitive_assessment.value_compensation_applied is False
    assert sensitive_assessment.recommendation_class.value == "LOW_PRIORITY"


def test_unknown_location_lowers_confidence_without_rejection_or_nearby_credit(
    scorer: OpportunityScorer, listing_factory: Callable[..., PropertyListing]
) -> None:
    listing = listing_factory(city="Unmapped Hamlet", has_parking=True)
    assessment = BuyerAssessmentService(scorer.profile).assess(
        listing,
        FilterResult(FilterDecision.REVIEW, listing, []),
        score(scorer, listing),
        None,
    )

    assert assessment.location_class is BuyerLocationClass.UNKNOWN
    assert assessment.location_penalty == 5
    assert assessment.confidence.value == "MEDIUM"
    assert not any("Near Kraków" in positive for positive in assessment.positives)
    assert any("distance from Kraków is unverified" in item for item in assessment.cautions)
