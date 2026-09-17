"""Tests for the normalized property listing model."""

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from app.models.property_listing import MarketType, PropertyListing, PropertyType


def listing_data() -> dict[str, object]:
    return {
        "source": "example",
        "source_listing_id": "listing-123",
        "url": "https://example.test/listing-123",
        "title": "Apartment in Dębniki",
        "transaction_type": "sale",
        "property_type": "apartment",
        "market_type": "secondary",
        "price_pln": 750_000,
        "area_m2": 75.0,
        "rooms": 3,
        "city": "Kraków",
    }


def test_valid_listing() -> None:
    listing = PropertyListing.model_validate(listing_data())

    assert listing.property_type is PropertyType.APARTMENT
    assert listing.market_type is MarketType.SECONDARY
    assert listing.fetched_at.tzinfo is UTC


@pytest.mark.parametrize("price", [0, -1])
def test_price_must_be_positive(price: int) -> None:
    data = listing_data() | {"price_pln": price}

    with pytest.raises(ValidationError):
        PropertyListing.model_validate(data)


@pytest.mark.parametrize("area", [0.0, -1.0])
def test_area_must_be_positive(area: float) -> None:
    data = listing_data() | {"area_m2": area}

    with pytest.raises(ValidationError):
        PropertyListing.model_validate(data)


def test_price_per_square_metre_is_derived() -> None:
    listing = PropertyListing.model_validate(listing_data())

    assert listing.price_per_m2_pln == 10_000.0


def test_optional_fields_are_supported() -> None:
    published_at = datetime(2026, 9, 1, 12, 0, tzinfo=UTC)
    data = listing_data() | {
        "district": "Dębniki",
        "construction_year": 2018,
        "condition": "fully_renovated",
        "has_parking": True,
        "has_garden": False,
        "seller_type": "agency",
        "published_at": published_at,
    }

    listing = PropertyListing.model_validate(data)

    assert listing.district == "Dębniki"
    assert listing.construction_year == 2018
    assert listing.published_at == published_at


@pytest.mark.parametrize(
    ("field", "value"),
    [("property_type", "land"), ("market_type", "rental")],
)
def test_invalid_enum_value_is_rejected(field: str, value: str) -> None:
    data = listing_data() | {field: value}

    with pytest.raises(ValidationError):
        PropertyListing.model_validate(data)
