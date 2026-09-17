"""Identity-safe listing event detection."""

from decimal import ROUND_HALF_UP, Decimal

from app.events.models import ListingEvent, ListingEventType
from app.models.property_listing import PropertyListing

PERCENT_PRECISION = Decimal("0.01")


def detect_listing_event(
    current: PropertyListing, previous: PropertyListing | None = None
) -> ListingEvent:
    """Compare two observations of the same source listing."""

    if previous is None:
        return ListingEvent(
            event_type=ListingEventType.NEW,
            current_listing=current,
            previous_listing=None,
            previous_price_pln=None,
            current_price_pln=current.price_pln,
            absolute_price_difference_pln=None,
            percentage_price_difference=None,
        )

    current_identity = (current.source, current.source_listing_id)
    previous_identity = (previous.source, previous.source_listing_id)
    if current_identity != previous_identity:
        raise ValueError(
            "Cannot compare listings with different identities: "
            f"current={current_identity!r}, previous={previous_identity!r}"
        )

    signed_difference = current.price_pln - previous.price_pln
    if signed_difference < 0:
        event_type = ListingEventType.PRICE_DROP
    elif signed_difference > 0:
        event_type = ListingEventType.PRICE_INCREASE
    else:
        event_type = ListingEventType.UNCHANGED

    percentage_difference = (
        Decimal(signed_difference) * Decimal(100) / Decimal(previous.price_pln)
    ).quantize(PERCENT_PRECISION, rounding=ROUND_HALF_UP)

    return ListingEvent(
        event_type=event_type,
        current_listing=current,
        previous_listing=previous,
        previous_price_pln=previous.price_pln,
        current_price_pln=current.price_pln,
        absolute_price_difference_pln=abs(signed_difference),
        percentage_price_difference=percentage_difference,
    )
