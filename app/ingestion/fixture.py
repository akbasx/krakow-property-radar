"""Deterministic fixture ingestion for local pipeline development."""

from datetime import UTC, datetime
from typing import Any

from app.models.property_listing import PropertyListing


class FixtureIngestionProvider:
    """Return a small fixed listing history without external access."""

    @property
    def provider_name(self) -> str:
        return "fixture"

    def fetch_listings(self) -> list[PropertyListing]:
        return [
            self._listing(
                source_listing_id="fixture-new-home",
                title="New matching apartment in Dębniki",
                price_pln=899_000,
            ),
            self._listing(
                source_listing_id="fixture-price-history",
                title="Apartment at original price",
                price_pln=900_000,
            ),
            self._listing(
                source_listing_id="fixture-price-history",
                title="Apartment after price drop",
                price_pln=850_000,
            ),
            self._listing(
                source_listing_id="fixture-price-history",
                title="Apartment after price increase",
                price_pln=950_000,
            ),
        ]

    def _listing(self, **overrides: Any) -> PropertyListing:
        listing_id = str(overrides["source_listing_id"])
        data: dict[str, Any] = {
            "source": self.provider_name,
            "source_listing_id": listing_id,
            "url": f"https://fixtures.example.test/{listing_id}",
            "title": "Fixture apartment",
            "transaction_type": "sale",
            "property_type": "apartment",
            "market_type": "secondary",
            "price_pln": 899_000,
            "area_m2": 68.0,
            "rooms": 3,
            "city": "Kraków",
            "district": "Dębniki",
            "has_parking": True,
            "has_garden": True,
            "construction_year": 2020,
            "fetched_at": datetime(2026, 1, 1, tzinfo=UTC),
        }
        data.update(overrides)
        return PropertyListing.model_validate(data)

