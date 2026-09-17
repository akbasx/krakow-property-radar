"""Focused tests for deterministic profile-relative opportunity scoring."""

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from app.config_loader import load_search_profile
from app.filters import FilterDecision, FilterResult
from app.models.property_listing import PropertyListing
from app.scoring import (
    DEFAULT_SHORTLIST_THRESHOLD,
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


def test_unknown_fields_are_neutral_and_confirmed_features_add_points(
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
        city="Wieliczka",
        district=None,
        price_pln=900_000,
        area_m2=500.0,
        has_parking=None,
        has_garden=None,
        construction_year=None,
    )
    result = score(scorer, listing)
    assert result.tier is not OpportunityTier.HIGHLY_RECOMMENDED
    assert "Outside Kraków — value advantage not yet verified" in result.cautions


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
