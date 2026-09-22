"""Read effective, manually verified listing facts without changing source records."""

from sqlalchemy import inspect, select

from app.database.models import ManualListingEnrichment
from app.models.property_listing import PropertyCondition
from app.recommendations.followup import _resolve_target


def parking_status_value(status: str | None) -> bool | None:
    """Normalize a manual parking status to the shared boolean fact model."""

    return {
        "confirmed": True,
        "not_available": False,
        "unknown": None,
    }.get(status)


def effective_listing(session, record, listing):
    """Overlay verified manual facts; explicit source conflicts remain persisted."""

    if "manual_listing_enrichments" not in inspect(session.get_bind()).get_table_names():
        return listing
    target = _resolve_target(session, record.id)
    manual = session.scalar(
        select(ManualListingEnrichment).where(
            ManualListingEnrichment.listing_id == target.listing_id
        )
    )
    if manual is None:
        return listing
    parking = (
        parking_status_value(manual.parking_status)
        if manual.parking_status is not None
        else listing.has_parking
    )
    updates = {
        "has_parking": parking,
        "street": manual.address if manual.address is not None else listing.street,
        "construction_year": (
            manual.construction_year
            if manual.construction_year is not None
            else listing.construction_year
        ),
        "condition": (
            PropertyCondition(manual.condition)
            if manual.condition is not None
            else listing.condition
        ),
        "floor": manual.floor if manual.floor is not None else listing.floor,
        "has_balcony": manual.balcony if manual.balcony is not None else listing.has_balcony,
        "has_terrace": manual.terrace if manual.terrace is not None else listing.has_terrace,
        "has_garden": manual.garden if manual.garden is not None else listing.has_garden,
        "garden_legal_status": manual.garden_legal_status,
    }
    return listing.model_copy(update=updates)
