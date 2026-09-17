"""Deterministic normalized listings for local pipeline development."""

from typing import Any

from app.models.property_listing import PropertyListing
from app.sources.base import SourceAdapter


class MockSourceAdapter(SourceAdapter):
    """Return representative fake listings without network access."""

    @property
    def source_name(self) -> str:
        return "mock"

    def fetch_listings(self) -> list[PropertyListing]:
        scenarios: list[dict[str, Any]] = [
            {
                "source_listing_id": "mock-clear-match",
                "title": "Modern apartment with garden in Dębniki",
                "price_pln": 899_000,
                "area_m2": 68.0,
                "rooms": 3,
                "district": "Dębniki",
                "has_parking": True,
                "construction_year": 2020,
                "has_garden": True,
            },
            {
                "source_listing_id": "mock-two-rooms",
                "title": "Two-room apartment",
                "rooms": 2,
            },
            {
                "source_listing_id": "mock-small-area",
                "title": "Compact three-room apartment",
                "area_m2": 59.9,
            },
            {
                "source_listing_id": "mock-over-budget",
                "title": "House above the price limit",
                "property_type": "house",
                "price_pln": 1_100_000,
            },
            {
                "source_listing_id": "mock-outside-city",
                "title": "Apartment outside Kraków",
                "city": "Wieliczka",
            },
            {
                "source_listing_id": "mock-no-parking",
                "title": "Apartment without parking",
                "has_parking": False,
            },
            {
                "source_listing_id": "mock-unknown-parking",
                "title": "Apartment with unconfirmed parking",
                "has_parking": None,
            },
            {
                "source_listing_id": "mock-renovated-older",
                "title": "Fully renovated apartment in an older building",
                "construction_year": 2005,
                "condition": "fully_renovated",
            },
            {
                "source_listing_id": "mock-no-district",
                "title": "Kraków apartment without district data",
                "district": None,
            },
            {
                "source_listing_id": "mock-no-garden",
                "title": "Apartment without a garden",
                "has_garden": False,
            },
        ]

        return [self._build_listing(**scenario) for scenario in scenarios]

    def _build_listing(self, **overrides: Any) -> PropertyListing:
        listing_id = str(overrides["source_listing_id"])
        data: dict[str, Any] = {
            "source": self.source_name,
            "source_listing_id": listing_id,
            "url": f"https://properties.example.test/{listing_id}",
            "title": "Mock Kraków apartment",
            "transaction_type": "sale",
            "property_type": "apartment",
            "market_type": "secondary",
            "price_pln": 800_000,
            "area_m2": 70.0,
            "rooms": 3,
            "city": "Kraków",
            "district": "Podgórze",
            "has_parking": True,
            "has_garden": True,
        }
        data.update(overrides)
        return PropertyListing.model_validate(data)
