"""Inventory-specific envelope around the shared normalized listing model."""

from dataclasses import dataclass
from datetime import datetime

from app.models.property_listing import PropertyListing


@dataclass(frozen=True, slots=True)
class InventorySeed:
    """One exported listing with source-supplied observation evidence."""

    listing: PropertyListing
    last_seen_at: datetime
    first_seen_at: datetime | None = None
    alternate_source_listing_ids: tuple[str, ...] = ()
    preserve_existing: bool = False

    @property
    def effective_first_seen_at(self) -> datetime:
        """Use last-seen evidence when the source has no earlier observation."""

        return self.first_seen_at or self.last_seen_at

    @property
    def observed_at(self) -> datetime:
        """Backward-compatible name for the most recent seed observation."""

        return self.last_seen_at
