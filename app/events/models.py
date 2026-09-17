"""Structured listing event models."""

from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum

from app.models.property_listing import PropertyListing


class ListingEventType(StrEnum):
    """Supported changes between observations of one listing."""

    NEW = "NEW"
    PRICE_DROP = "PRICE_DROP"
    PRICE_INCREASE = "PRICE_INCREASE"
    UNCHANGED = "UNCHANGED"


@dataclass(frozen=True, slots=True)
class ListingEvent:
    """A deterministic comparison between current and previous listing states."""

    event_type: ListingEventType
    current_listing: PropertyListing
    previous_listing: PropertyListing | None
    previous_price_pln: int | None
    current_price_pln: int
    absolute_price_difference_pln: int | None
    percentage_price_difference: Decimal | None

