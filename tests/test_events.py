"""Tests for deterministic listing event detection."""

from collections.abc import Callable
from decimal import Decimal
from typing import Any

import pytest

from app.events import ListingEventType, detect_listing_event
from app.models.property_listing import PropertyListing
from app.sources import MockSourceAdapter


@pytest.fixture
def listing_factory() -> Callable[..., PropertyListing]:
    baseline = MockSourceAdapter().fetch_listings()[0]

    def create(**changes: Any) -> PropertyListing:
        data = baseline.model_dump(exclude={"price_per_m2_pln"})
        data.update(changes)
        return PropertyListing.model_validate(data)

    return create


def test_no_previous_listing_is_new(
    listing_factory: Callable[..., PropertyListing],
) -> None:
    current = listing_factory(price_pln=900_000)

    event = detect_listing_event(current)

    assert event.event_type is ListingEventType.NEW
    assert event.previous_listing is None
    assert event.previous_price_pln is None
    assert event.current_price_pln == 900_000
    assert event.absolute_price_difference_pln is None
    assert event.percentage_price_difference is None


def test_lower_price_is_price_drop_with_correct_differences(
    listing_factory: Callable[..., PropertyListing],
) -> None:
    previous = listing_factory(price_pln=900_000)
    current = listing_factory(price_pln=810_000)

    event = detect_listing_event(current, previous)

    assert event.event_type is ListingEventType.PRICE_DROP
    assert event.previous_price_pln == 900_000
    assert event.current_price_pln == 810_000
    assert event.absolute_price_difference_pln == 90_000
    assert event.percentage_price_difference == Decimal("-10.00")


def test_higher_price_is_price_increase_with_correct_differences(
    listing_factory: Callable[..., PropertyListing],
) -> None:
    previous = listing_factory(price_pln=900_000)
    current = listing_factory(price_pln=990_000)

    event = detect_listing_event(current, previous)

    assert event.event_type is ListingEventType.PRICE_INCREASE
    assert event.absolute_price_difference_pln == 90_000
    assert event.percentage_price_difference == Decimal("10.00")


def test_identical_price_is_unchanged(
    listing_factory: Callable[..., PropertyListing],
) -> None:
    previous = listing_factory(price_pln=900_000)
    current = listing_factory(price_pln=900_000, title="Updated title")

    event = detect_listing_event(current, previous)

    assert event.event_type is ListingEventType.UNCHANGED
    assert event.absolute_price_difference_pln == 0
    assert event.percentage_price_difference == Decimal("0.00")


def test_identity_mismatch_fails_clearly(
    listing_factory: Callable[..., PropertyListing],
) -> None:
    previous = listing_factory(source_listing_id="first")
    current = listing_factory(source_listing_id="second")

    with pytest.raises(ValueError, match="different identities"):
        detect_listing_event(current, previous)

