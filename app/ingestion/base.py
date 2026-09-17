"""Boundary for compliant normalized listing ingestion."""

from typing import Protocol

from app.models.property_listing import PropertyListing


class IngestionProvider(Protocol):
    """Provider that emits normalized listings without leaking input formats."""

    @property
    def provider_name(self) -> str:
        """Return a stable name for the ingestion mechanism."""
        ...

    def fetch_listings(self) -> list[PropertyListing]:
        """Return normalized listings from this provider."""
        ...

