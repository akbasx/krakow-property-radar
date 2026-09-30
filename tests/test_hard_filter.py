"""Tests for hard-filter decisions and their structured reasons."""

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from app.config_loader import load_search_profile
from app.filters import FilterDecision, HardFilterEngine
from app.models.property_listing import PropertyListing
from app.sources import MockSourceAdapter

PROJECT_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def engine() -> HardFilterEngine:
    profile = load_search_profile(PROJECT_ROOT / "config" / "search_profile.yaml")
    return HardFilterEngine(profile)


@pytest.fixture
def listing_factory() -> Callable[..., PropertyListing]:
    baseline = MockSourceAdapter().fetch_listings()[0]

    def create(**changes: Any) -> PropertyListing:
        data = baseline.model_dump(exclude={"price_per_m2_pln"})
        data.update(changes)
        return PropertyListing.model_validate(data)

    return create


@pytest.mark.parametrize(
    ("changes", "expected_reason"),
    [
        ({"area_m2": 59.9}, "Area"),
        ({"price_pln": 900_001}, "Price"),
        ({"has_parking": False}, "Parking"),
        ({"transaction_type": "rent"}, "Transaction"),
    ],
)
def test_hard_rule_failure_rejects_listing(
    engine: HardFilterEngine,
    listing_factory: Callable[..., PropertyListing],
    changes: dict[str, object],
    expected_reason: str,
) -> None:
    result = engine.evaluate(listing_factory(**changes))

    assert result.decision is FilterDecision.REJECT
    assert any(expected_reason in reason for reason in result.reasons)
    assert all(reason.endswith(".") for reason in result.reasons)


def test_valid_listing_matches(
    engine: HardFilterEngine, listing_factory: Callable[..., PropertyListing]
) -> None:
    result = engine.evaluate(listing_factory())

    assert result.decision is FilterDecision.MATCH
    assert result.reasons == []


def test_below_preferred_minimum_price_still_matches(
    engine: HardFilterEngine, listing_factory: Callable[..., PropertyListing]
) -> None:
    result = engine.evaluate(listing_factory(price_pln=499_000))

    assert result.decision is FilterDecision.MATCH


@pytest.mark.parametrize("rooms", [1, 2])
def test_room_count_is_unrestricted(
    engine: HardFilterEngine,
    listing_factory: Callable[..., PropertyListing],
    rooms: int,
) -> None:
    result = engine.evaluate(listing_factory(rooms=rooms, area_m2=60.0))

    assert result.decision is FilterDecision.MATCH


@pytest.mark.parametrize("price", [899_999, 900_000])
def test_price_at_or_below_hard_maximum_is_allowed(
    engine: HardFilterEngine,
    listing_factory: Callable[..., PropertyListing],
    price: int,
) -> None:
    assert engine.evaluate(listing_factory(price_pln=price)).decision is FilterDecision.MATCH


def test_unknown_parking_requires_review(
    engine: HardFilterEngine, listing_factory: Callable[..., PropertyListing]
) -> None:
    result = engine.evaluate(listing_factory(has_parking=None))

    assert result.decision is FilterDecision.REVIEW
    assert result.reasons == ["Parking is required but its availability is unknown."]


def test_rejection_takes_precedence_over_unknown_parking(
    engine: HardFilterEngine, listing_factory: Callable[..., PropertyListing]
) -> None:
    result = engine.evaluate(listing_factory(area_m2=55.0, has_parking=None))

    assert result.decision is FilterDecision.REJECT
    assert any("Area" in reason for reason in result.reasons)
    assert any("Parking" in reason for reason in result.reasons)


def test_outside_city_without_distance_evidence_requires_review(
    engine: HardFilterEngine, listing_factory: Callable[..., PropertyListing]
) -> None:
    result = engine.evaluate(listing_factory(city="Wieliczka"))

    assert result.decision is FilterDecision.REVIEW
    assert any("near the preferred city" in reason for reason in result.reasons)
    assert any("exact 15 km distance is unavailable" in reason for reason in result.reasons)


def test_unknown_locality_stays_reviewable_without_nearby_claim(
    engine: HardFilterEngine, listing_factory: Callable[..., PropertyListing]
) -> None:
    result = engine.evaluate(listing_factory(city="Unmapped Hamlet"))

    assert result.decision is FilterDecision.REVIEW
    assert any("distance is not classified" in reason for reason in result.reasons)


@pytest.mark.parametrize(
    ("changes", "hard_reason"),
    [
        ({"city": "Wieliczka", "has_parking": False}, "Parking"),
        ({"city": "Wieliczka", "area_m2": 59.9}, "Area"),
    ],
)
def test_outside_city_review_does_not_override_hard_rejection(
    engine: HardFilterEngine,
    listing_factory: Callable[..., PropertyListing],
    changes: dict[str, object],
    hard_reason: str,
) -> None:
    result = engine.evaluate(listing_factory(**changes))

    assert result.decision is FilterDecision.REJECT
    assert any(hard_reason in reason for reason in result.reasons)
    assert any("approximate locality mapping" in reason for reason in result.reasons)


@pytest.mark.parametrize(
    "changes",
    [
        {"construction_year": 2000, "condition": "fully_renovated"},
        {"has_garden": False},
        {"district": None},
        {"district": "Nowa Huta"},
    ],
)
def test_preferences_do_not_cause_rejection(
    engine: HardFilterEngine,
    listing_factory: Callable[..., PropertyListing],
    changes: dict[str, object],
) -> None:
    result = engine.evaluate(listing_factory(**changes))

    assert result.decision is FilterDecision.MATCH


def test_multiple_hard_failures_return_multiple_reasons(
    engine: HardFilterEngine, listing_factory: Callable[..., PropertyListing]
) -> None:
    listing = listing_factory(price_pln=900_001, area_m2=50.0, has_parking=False)

    result = engine.evaluate(listing)

    assert result.decision is FilterDecision.REJECT
    assert len(result.reasons) == 3
    assert any("Price" in reason for reason in result.reasons)
    assert any("Area" in reason for reason in result.reasons)
    assert any("Parking" in reason for reason in result.reasons)


def test_mock_scenarios_have_expected_decisions(engine: HardFilterEngine) -> None:
    results = {
        result.listing.source_listing_id: result.decision
        for result in map(engine.evaluate, MockSourceAdapter().fetch_listings())
    }

    assert results == {
        "mock-clear-match": FilterDecision.MATCH,
        "mock-two-rooms": FilterDecision.MATCH,
        "mock-small-area": FilterDecision.REJECT,
        "mock-over-budget": FilterDecision.REJECT,
        "mock-outside-city": FilterDecision.REVIEW,
        "mock-no-parking": FilterDecision.REJECT,
        "mock-unknown-parking": FilterDecision.REVIEW,
        "mock-renovated-older": FilterDecision.MATCH,
        "mock-no-district": FilterDecision.MATCH,
        "mock-no-garden": FilterDecision.MATCH,
    }
