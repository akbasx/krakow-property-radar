"""Central conversion between normalized models and ORM records."""

from datetime import UTC, datetime

from app.database.models import ListingRecord
from app.models.property_listing import PropertyListing
from app.normalize.buyer_criteria import CRITERIA_COLUMNS


def ensure_utc(value: datetime) -> datetime:
    """Return an aware UTC datetime, accounting for SQLite's naive round trips."""

    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def listing_to_record(
    listing: PropertyListing, *, first_seen_at: datetime, last_seen_at: datetime
) -> ListingRecord:
    """Create a new ORM record from a normalized listing."""

    record = ListingRecord(
        source=listing.source,
        source_listing_id=listing.source_listing_id,
        first_seen_at=ensure_utc(first_seen_at),
        last_seen_at=ensure_utc(last_seen_at),
    )
    update_record_from_listing(record, listing)
    return record


def update_record_from_listing(record: ListingRecord, listing: PropertyListing) -> None:
    """Copy the newest normalized fields onto an existing record."""

    record.source = listing.source
    record.source_listing_id = listing.source_listing_id
    record.transaction_type = listing.transaction_type.value
    record.title = listing.title
    record.url = listing.url
    record.property_type = listing.property_type.value
    record.market_type = listing.market_type.value
    record.price_pln = listing.price_pln
    record.area_m2 = listing.area_m2
    record.rooms = listing.rooms
    record.city = listing.city
    record.district = listing.district
    record.neighbourhood = listing.neighbourhood
    record.street = listing.street
    record.latitude = listing.latitude
    record.longitude = listing.longitude
    record.construction_year = listing.construction_year
    record.condition = listing.condition.value if listing.condition is not None else None
    for field in CRITERIA_COLUMNS:
        setattr(record, field, getattr(listing, field))
    record.floor = listing.floor
    record.total_floors = listing.total_floors
    record.has_parking = listing.has_parking
    record.parking_description = listing.parking_description
    record.has_garden = listing.has_garden
    record.garden_area_m2 = listing.garden_area_m2
    record.has_balcony = listing.has_balcony
    record.has_terrace = listing.has_terrace
    record.description = listing.description
    record.seller_type = listing.seller_type.value if listing.seller_type is not None else None
    record.published_at = (
        ensure_utc(listing.published_at) if listing.published_at is not None else None
    )
    record.fetched_at = ensure_utc(listing.fetched_at)


def record_to_listing(record: ListingRecord) -> PropertyListing:
    """Reconstruct the normalized model stored in an ORM listing record."""

    return PropertyListing.model_validate(
        {
            "source": record.source,
            "source_listing_id": record.source_listing_id,
            "transaction_type": record.transaction_type,
            "title": record.title,
            "url": record.url,
            "property_type": record.property_type,
            "market_type": record.market_type,
            "price_pln": record.price_pln,
            "area_m2": record.area_m2,
            "rooms": record.rooms,
            "city": record.city,
            "district": record.district,
            "neighbourhood": record.neighbourhood,
            "street": record.street,
            "latitude": record.latitude,
            "longitude": record.longitude,
            "construction_year": record.construction_year,
            "condition": record.condition,
            **{field: getattr(record, field) for field in CRITERIA_COLUMNS},
            "floor": record.floor,
            "total_floors": record.total_floors,
            "has_parking": record.has_parking,
            "parking_description": record.parking_description,
            "has_garden": record.has_garden,
            "garden_area_m2": record.garden_area_m2,
            "has_balcony": record.has_balcony,
            "has_terrace": record.has_terrace,
            "description": record.description,
            "seller_type": record.seller_type,
            "published_at": (
                ensure_utc(record.published_at) if record.published_at is not None else None
            ),
            "fetched_at": ensure_utc(record.fetched_at),
        }
    )

