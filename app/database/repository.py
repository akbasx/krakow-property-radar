"""Transaction-scoped persistence operations for listing observations."""

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.database.conversion import (
    ensure_utc,
    listing_to_record,
    record_to_listing,
    update_record_from_listing,
)
from app.database.models import ListingRecord, PriceHistoryRecord
from app.events import ListingEvent, detect_listing_event
from app.models.property_listing import PropertyListing


class ListingRepository:
    """Own all SQLAlchemy access for normalized listing persistence."""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self.session_factory = session_factory

    def get_listing(self, source: str, source_listing_id: str) -> PropertyListing | None:
        """Return the latest normalized listing for one source identity."""

        with self.session_factory() as session:
            record = self._find_record(session, source, source_listing_id)
            return record_to_listing(record) if record is not None else None

    def list_listings(self) -> list[PropertyListing]:
        """Return all latest normalized listings in stable identity order."""

        with self.session_factory() as session:
            statement = select(ListingRecord).order_by(
                ListingRecord.source, ListingRecord.source_listing_id
            )
            return [record_to_listing(record) for record in session.scalars(statement)]

    def save_new_listing(
        self, listing: PropertyListing, *, observed_at: datetime | None = None
    ) -> ListingEvent:
        """Persist an unseen listing and return its NEW event."""

        timestamp = ensure_utc(observed_at or listing.fetched_at)
        with self.session_factory.begin() as session:
            record = listing_to_record(
                listing, first_seen_at=timestamp, last_seen_at=timestamp
            )
            session.add(record)
        return detect_listing_event(listing)

    def update_existing_listing(
        self, listing: PropertyListing, *, observed_at: datetime | None = None
    ) -> ListingEvent:
        """Update an existing record and return its detected price event."""

        timestamp = ensure_utc(observed_at or listing.fetched_at)
        with self.session_factory.begin() as session:
            record = self._find_record(session, listing.source, listing.source_listing_id)
            if record is None:
                raise LookupError(
                    f"Listing not found: {(listing.source, listing.source_listing_id)!r}"
                )
            return self._update_record(session, record, listing, timestamp)

    def upsert_observation(
        self, listing: PropertyListing, *, observed_at: datetime | None = None
    ) -> ListingEvent:
        """Persist one observation and return its NEW or price-change event."""

        timestamp = ensure_utc(observed_at or listing.fetched_at)
        with self.session_factory.begin() as session:
            record = self._find_record(session, listing.source, listing.source_listing_id)
            if record is None:
                session.add(
                    listing_to_record(
                        listing, first_seen_at=timestamp, last_seen_at=timestamp
                    )
                )
                return detect_listing_event(listing)
            return self._update_record(session, record, listing, timestamp)

    def get_price_history(
        self, source: str, source_listing_id: str
    ) -> list[PriceHistoryRecord]:
        """Return detached price changes ordered by observation time and row id."""

        with self.session_factory() as session:
            statement = (
                select(PriceHistoryRecord)
                .join(PriceHistoryRecord.listing)
                .where(
                    ListingRecord.source == source,
                    ListingRecord.source_listing_id == source_listing_id,
                )
                .order_by(PriceHistoryRecord.changed_at, PriceHistoryRecord.id)
            )
            records = session.scalars(statement).all()
            return [
                PriceHistoryRecord(
                    id=record.id,
                    listing_id=record.listing_id,
                    previous_price_pln=record.previous_price_pln,
                    new_price_pln=record.new_price_pln,
                    changed_at=ensure_utc(record.changed_at),
                )
                for record in records
            ]

    def get_seen_timestamps(
        self, source: str, source_listing_id: str
    ) -> tuple[datetime, datetime] | None:
        """Return aware UTC first/last seen timestamps for an identity."""

        with self.session_factory() as session:
            record = self._find_record(session, source, source_listing_id)
            if record is None:
                return None
            return ensure_utc(record.first_seen_at), ensure_utc(record.last_seen_at)

    @staticmethod
    def _find_record(
        session: Session, source: str, source_listing_id: str
    ) -> ListingRecord | None:
        statement = select(ListingRecord).where(
            ListingRecord.source == source,
            ListingRecord.source_listing_id == source_listing_id,
        )
        return session.scalar(statement)

    @staticmethod
    def _update_record(
        session: Session,
        record: ListingRecord,
        listing: PropertyListing,
        observed_at: datetime,
    ) -> ListingEvent:
        previous = record_to_listing(record)
        event = detect_listing_event(listing, previous)
        if listing.price_pln != previous.price_pln:
            session.add(
                PriceHistoryRecord(
                    listing=record,
                    previous_price_pln=previous.price_pln,
                    new_price_pln=listing.price_pln,
                    changed_at=observed_at,
                )
            )
        update_record_from_listing(record, listing)
        record.last_seen_at = observed_at
        return event
