"""Read and explicitly save manual facts without changing source records."""

from datetime import UTC, datetime

from pydantic import TypeAdapter
from sqlalchemy import inspect, select

from app.database.models import ListingRecord, ManualListingEnrichment
from app.models.property_listing import PropertyCondition, PropertyListing
from app.normalize.buyer_criteria import CRITERIA_COLUMNS
from app.recommendations.followup import _resolve_target

MANUAL_FIELD_COLUMNS = {
    **{field: field for field in CRITERIA_COLUMNS},
    "total_floors": "total_floors",
    "parking": "parking_status",
    "year": "construction_year",
    "address": "address",
    "condition": "condition",
    "floor": "floor",
    "elevator": "elevator",
    "balcony": "balcony",
    "terrace": "terrace",
    "garden": "garden",
    "garden_legal_status": "garden_legal_status",
    "notes": "notes",
}


def parking_status_value(status: str | None) -> bool | None:
    """Normalize a manual parking status to the shared boolean fact model."""

    return {
        "confirmed": True,
        "not_available": False,
        "unknown": None,
    }.get(status)


def save_manual_facts(
    session, listing_id: int, values: dict[str, object], *, allow_overwrite: bool
):
    """Save explicit facts to the canonical manual record, never to source facts.

    Returns ``(applied, conflicts)`` keyed by proposal/manual field name.  A
    record is created only when at least one value is actually accepted.
    """

    record = session.get(ListingRecord, listing_id)
    if record is None:
        raise LookupError(f"Listing not found: DB {listing_id}")
    target = _resolve_target(session, listing_id)
    manual = session.scalar(
        select(ManualListingEnrichment).where(
            ManualListingEnrichment.listing_id == target.listing_id
        )
    )
    accepted = {}
    conflicts = {}
    for field, value in values.items():
        if field not in MANUAL_FIELD_COLUMNS or value is None:
            continue
        if field in CRITERIA_COLUMNS or field == "total_floors":
            value = TypeAdapter(
                PropertyListing.model_fields[field].rebuild_annotation()
            ).validate_python(value)
        column = MANUAL_FIELD_COLUMNS[field]
        current = None if manual is None else getattr(manual, column)
        if current is not None and current != value and not allow_overwrite:
            conflicts[field] = current
            continue
        if current != value:
            accepted[field] = value
    if not accepted:
        return accepted, conflicts
    now = datetime.now(UTC)
    if manual is None:
        manual = ManualListingEnrichment(
            listing_id=target.listing_id, verified_at=now, updated_at=now
        )
        session.add(manual)
    for field, value in accepted.items():
        setattr(manual, MANUAL_FIELD_COLUMNS[field], value)
    manual.updated_at = now
    return accepted, conflicts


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
    return apply_manual_facts(listing, manual)


def apply_manual_facts(listing, manual):
    """Apply a resolved manual record, also used by batched read-only ranking."""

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
        "elevator": manual.elevator if manual.elevator is not None else listing.elevator,
        "has_balcony": manual.balcony if manual.balcony is not None else listing.has_balcony,
        "has_terrace": manual.terrace if manual.terrace is not None else listing.has_terrace,
        "has_garden": manual.garden if manual.garden is not None else listing.has_garden,
        "garden_legal_status": manual.garden_legal_status,
    }
    cautions = list(listing.buyer_criteria_cautions)
    for field in (*CRITERIA_COLUMNS, "total_floors"):
        value = getattr(manual, field, None)
        if value is not None:
            source_value = getattr(listing, field)
            if source_value is not None and source_value != value:
                cautions.append(f"Conflicting {field} evidence; manual fact retained")
            updates[field] = value
    updates["buyer_criteria_cautions"] = tuple(dict.fromkeys(cautions))
    return listing.model_copy(update=updates)
