"""Transaction-scoped persistence operations for listing observations."""

import json
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import inspect, select
from sqlalchemy.orm import Session, sessionmaker

from app.database.conversion import (
    ensure_utc,
    listing_to_record,
    record_to_listing,
    update_record_from_listing,
)
from app.database.models import (
    ListingIdentityAlias,
    ListingRecord,
    NotificationOutboxRecord,
    PriceHistoryRecord,
)
from app.events import ListingEvent, detect_listing_event
from app.models.property_listing import PropertyListing
from app.scoring import OpportunityScore, OpportunityTier
from app.translation.real_estate_glossary import TRANSLATION_NORMALIZATION_VERSION

MONITORED_ORIGIN = "MONITORED"
SEEDED_ORIGIN = "SEEDED"


@dataclass(frozen=True, slots=True)
class ShortlistedListing:
    """Detached listing plus its latest persisted opportunity metadata."""

    listing: PropertyListing
    score: int
    tier: OpportunityTier
    reasons: list[str]
    cautions: list[str]
    updated_at: datetime
    translated_title_tr: str | None


@dataclass(frozen=True, slots=True)
class ScoredInventoryListing:
    """Detached inventory row with persisted scoring and observation metadata."""

    listing: PropertyListing
    score: int
    tier: OpportunityTier
    reasons: list[str]
    cautions: list[str]
    last_seen_at: datetime
    origin: str


@dataclass(frozen=True, slots=True)
class PendingNotification:
    """Detached pending Telegram delivery with its persisted listing."""

    id: int
    event_key: str
    event_type: str
    rendered_message: str
    status: str
    attempts: int
    listing_id: int
    listing: PropertyListing


class ListingRepository:
    """Own all SQLAlchemy access for normalized listing persistence."""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self.session_factory = session_factory

    def enqueue_notification(
        self,
        listing: PropertyListing,
        *,
        event_key: str,
        event_type: str,
        rendered_message: str,
        created_at: datetime | None = None,
    ) -> PendingNotification:
        """Persist one idempotent notification intent before delivery."""

        timestamp = ensure_utc(created_at or datetime.now(UTC))
        with self.session_factory.begin() as session:
            existing = session.scalar(
                select(NotificationOutboxRecord).where(
                    NotificationOutboxRecord.event_key == event_key
                )
            )
            if existing is None:
                listing_record = self._find_record(
                    session, listing.source, listing.source_listing_id
                )
                if listing_record is None:
                    raise LookupError("Notification requires a persisted listing.")
                existing = NotificationOutboxRecord(
                    listing_id=listing_record.id,
                    event_key=event_key,
                    event_type=event_type,
                    rendered_message=rendered_message,
                    status="PENDING",
                    attempts=0,
                    created_at=timestamp,
                )
                session.add(existing)
                session.flush()
            return self._to_pending_notification(session, existing)

    def list_pending_notifications(self, *, limit: int = 20) -> list[PendingNotification]:
        """Return oldest pending intents without changing retry state."""

        with self.session_factory() as session:
            if not inspect(session.get_bind()).has_table("notification_outbox"):
                return []
            records = session.scalars(
                select(NotificationOutboxRecord)
                .where(NotificationOutboxRecord.status == "PENDING")
                .order_by(NotificationOutboxRecord.created_at, NotificationOutboxRecord.id)
                .limit(limit)
            ).all()
            return [self._to_pending_notification(session, record) for record in records]

    def has_pending_notification(self, source: str, source_listing_id: str) -> bool:
        """Check pending state through the same direct-or-alias identity lookup."""

        with self.session_factory() as session:
            if not inspect(session.get_bind()).has_table("notification_outbox"):
                return False
            listing = self._find_record(session, source, source_listing_id)
            if listing is None:
                return False
            return session.scalar(
                select(NotificationOutboxRecord.id).where(
                    NotificationOutboxRecord.listing_id == listing.id,
                    NotificationOutboxRecord.status == "PENDING",
                )
            ) is not None

    def record_notification_attempt(
        self,
        notification_id: int,
        *,
        delivered: bool,
        error: str | None = None,
        attempted_at: datetime | None = None,
    ) -> None:
        """Record one delivery outcome without exposing transport credentials."""

        timestamp = ensure_utc(attempted_at or datetime.now(UTC))
        with self.session_factory.begin() as session:
            record = session.get(NotificationOutboxRecord, notification_id)
            if record is None:
                raise LookupError(f"Notification outbox row not found: {notification_id}")
            if record.status == "DELIVERED":
                return
            record.attempts += 1
            record.last_attempt_at = timestamp
            record.last_error = None if delivered else (error or "Delivery failed.")[:500]
            if delivered:
                record.status = "DELIVERED"
                record.delivered_at = timestamp

    @staticmethod
    def _to_pending_notification(
        session: Session, record: NotificationOutboxRecord
    ) -> PendingNotification:
        listing_record = session.get(ListingRecord, record.listing_id)
        if listing_record is None:
            raise LookupError("Notification outbox listing no longer exists.")
        return PendingNotification(
            id=record.id,
            event_key=record.event_key,
            event_type=record.event_type,
            rendered_message=record.rendered_message,
            status=record.status,
            attempts=record.attempts,
            listing_id=record.listing_id,
            listing=record_to_listing(listing_record),
        )

    def get_listing(self, source: str, source_listing_id: str) -> PropertyListing | None:
        """Return the latest normalized listing for one source identity."""

        with self.session_factory() as session:
            record = self._find_record(session, source, source_listing_id)
            if record is None:
                return None
            listing = record_to_listing(record)
            if (record.source, record.source_listing_id) != (source, source_listing_id):
                listing = listing.model_copy(
                    update={"source": source, "source_listing_id": source_listing_id}
                )
            return listing

    def list_listings(self) -> list[PropertyListing]:
        """Return all latest normalized listings in stable identity order."""

        with self.session_factory() as session:
            statement = select(ListingRecord).order_by(
                ListingRecord.source, ListingRecord.source_listing_id
            )
            return [record_to_listing(record) for record in session.scalars(statement)]

    def get_title_translation(
        self, source: str, source_listing_id: str, original_title: str
    ) -> str | None:
        """Return a Turkish title only when it belongs to the exact current title."""

        with self.session_factory() as session:
            record = self._find_record(session, source, source_listing_id)
            if (
                record is None
                or record.translation_source_title != original_title
                or record.translation_normalization_version
                != TRANSLATION_NORMALIZATION_VERSION
            ):
                return None
            return record.translated_title_tr

    def save_title_translation(
        self,
        source: str,
        source_listing_id: str,
        original_title: str,
        translated_title_tr: str,
    ) -> None:
        """Cache one translation separately from the authoritative listing title."""

        with self.session_factory.begin() as session:
            record = self._find_record(session, source, source_listing_id)
            if record is None:
                raise LookupError(f"Listing not found: {(source, source_listing_id)!r}")
            if record.title != original_title:
                raise ValueError("Cannot cache a translation for a stale listing title.")
            record.translation_source_title = original_title
            record.translated_title_tr = translated_title_tr
            record.translation_normalization_version = TRANSLATION_NORMALIZATION_VERSION

    def save_opportunity_score(
        self,
        source: str,
        source_listing_id: str,
        opportunity: OpportunityScore | None,
        *,
        scored_at: datetime | None = None,
    ) -> None:
        """Update only shortlist metadata; never create listing events."""

        with self.session_factory.begin() as session:
            record = self._find_record(session, source, source_listing_id)
            if record is None:
                raise LookupError(f"Listing not found: {(source, source_listing_id)!r}")
            if opportunity is None:
                record.opportunity_score = None
                record.opportunity_tier = None
                record.is_shortlisted = False
                record.scoring_reasons = None
                record.scoring_cautions = None
            else:
                record.opportunity_score = opportunity.score
                record.opportunity_tier = opportunity.tier.value
                record.is_shortlisted = opportunity.shortlisted
                record.scoring_reasons = json.dumps(opportunity.reasons, ensure_ascii=False)
                record.scoring_cautions = json.dumps(opportunity.cautions, ensure_ascii=False)
            record.opportunity_scored_at = ensure_utc(scored_at or datetime.now(UTC))

    def list_shortlisted(
        self, *, min_score: int = 65, limit: int = 20
    ) -> list[ShortlistedListing]:
        """Return current shortlisted rows by score and most recent scoring time."""

        with self.session_factory() as session:
            statement = (
                select(ListingRecord)
                .where(
                    ListingRecord.is_shortlisted.is_(True),
                    ListingRecord.opportunity_score >= min_score,
                )
                .order_by(
                    ListingRecord.opportunity_score.desc(),
                    ListingRecord.opportunity_scored_at.desc(),
                )
                .limit(limit)
            )
            return [self._to_shortlisted(record) for record in session.scalars(statement)]

    def list_scored_inventory(self) -> list[ScoredInventoryListing]:
        """Return all scored inventory without imposing shortlist membership."""

        with self.session_factory() as session:
            statement = (
                select(ListingRecord)
                .where(
                    ListingRecord.opportunity_score.is_not(None),
                    ListingRecord.opportunity_tier.is_not(None),
                )
                .order_by(
                    ListingRecord.opportunity_score.desc(),
                    ListingRecord.last_seen_at.desc(),
                    ListingRecord.source,
                    ListingRecord.source_listing_id,
                )
            )
            return [
                self._to_scored_inventory(record)
                for record in session.scalars(statement)
            ]

    @staticmethod
    def _to_scored_inventory(record: ListingRecord) -> ScoredInventoryListing:
        if record.opportunity_score is None or record.opportunity_tier is None:
            raise ValueError("Scored inventory row is missing opportunity metadata.")
        return ScoredInventoryListing(
            listing=record_to_listing(record),
            score=record.opportunity_score,
            tier=OpportunityTier(record.opportunity_tier),
            reasons=json.loads(record.scoring_reasons or "[]"),
            cautions=json.loads(record.scoring_cautions or "[]"),
            last_seen_at=ensure_utc(record.last_seen_at),
            origin=record.inventory_origin,
        )

    @staticmethod
    def _to_shortlisted(record: ListingRecord) -> ShortlistedListing:
        if (
            record.opportunity_score is None
            or record.opportunity_tier is None
            or record.opportunity_scored_at is None
        ):
            raise ValueError("Shortlisted row is missing opportunity metadata.")
        return ShortlistedListing(
            listing=record_to_listing(record),
            score=record.opportunity_score,
            tier=OpportunityTier(record.opportunity_tier),
            reasons=json.loads(record.scoring_reasons or "[]"),
            cautions=json.loads(record.scoring_cautions or "[]"),
            updated_at=ensure_utc(record.opportunity_scored_at),
            translated_title_tr=(
                record.translated_title_tr
                if record.translation_source_title == record.title
                and record.translation_normalization_version
                == TRANSLATION_NORMALIZATION_VERSION
                else None
            ),
        )

    def save_new_listing(
        self, listing: PropertyListing, *, observed_at: datetime | None = None
    ) -> ListingEvent:
        """Persist an unseen listing and return its NEW event."""

        timestamp = ensure_utc(observed_at or listing.fetched_at)
        with self.session_factory.begin() as session:
            record = listing_to_record(
                listing, first_seen_at=timestamp, last_seen_at=timestamp
            )
            record.inventory_origin = MONITORED_ORIGIN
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
                record = listing_to_record(
                    listing, first_seen_at=timestamp, last_seen_at=timestamp
                )
                record.inventory_origin = MONITORED_ORIGIN
                session.add(record)
                return detect_listing_event(listing)
            record.inventory_origin = MONITORED_ORIGIN
            return self._update_record(session, record, listing, timestamp)

    def upsert_seeded_inventory(
        self,
        listing: PropertyListing,
        *,
        first_seen_at: datetime,
        last_seen_at: datetime,
        alternate_source_listing_ids: tuple[str, ...] = (),
        preserve_existing: bool = False,
    ) -> bool:
        """Store a seed snapshot without producing events or price history.

        Returns true when the seed created a new identity. A seed never downgrades
        an identity that has already been observed by monitoring or email.
        """

        first_timestamp = ensure_utc(first_seen_at)
        last_timestamp = ensure_utc(last_seen_at)
        if first_timestamp > last_timestamp:
            raise ValueError("first_seen_at cannot be later than last_seen_at.")
        with self.session_factory.begin() as session:
            record = self._find_record(session, listing.source, listing.source_listing_id)
            if record is None:
                for alternate_id in alternate_source_listing_ids:
                    candidate = self._find_record(session, listing.source, alternate_id)
                    if candidate is not None and self._alias_is_unambiguous(
                        session, candidate, listing.source_listing_id
                    ):
                        record = candidate
                        break
            if record is None:
                record = listing_to_record(
                    listing,
                    first_seen_at=first_timestamp,
                    last_seen_at=last_timestamp,
                )
                record.inventory_origin = SEEDED_ORIGIN
                session.add(record)
                session.flush()
                self._add_identity_aliases(
                    session, record, alternate_source_listing_ids
                )
                return True
            aliases = (listing.source_listing_id, *alternate_source_listing_ids)
            self._add_identity_aliases(session, record, aliases)
            record.first_seen_at = min(
                ensure_utc(record.first_seen_at), first_timestamp
            )
            if last_timestamp >= ensure_utc(record.last_seen_at):
                record.last_seen_at = last_timestamp
                if preserve_existing:
                    return False
                listing = listing.model_copy(
                    update={
                        "source": record.source,
                        "source_listing_id": record.source_listing_id,
                    }
                )
                update_record_from_listing(record, listing)
            if not record.inventory_origin:
                record.inventory_origin = MONITORED_ORIGIN
            return False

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
        record = session.scalar(statement)
        if record is not None:
            return record
        alias_statement = (
            select(ListingRecord)
            .join(
                ListingIdentityAlias,
                ListingIdentityAlias.listing_id == ListingRecord.id,
            )
            .where(
                ListingIdentityAlias.source == source,
                ListingIdentityAlias.alias_listing_id == source_listing_id,
            )
        )
        return session.scalar(alias_statement)

    @staticmethod
    def _add_identity_aliases(
        session: Session,
        record: ListingRecord,
        aliases: tuple[str, ...],
    ) -> None:
        for alias in dict.fromkeys(aliases):
            if not alias or alias == record.source_listing_id:
                continue
            existing = session.scalar(
                select(ListingIdentityAlias).where(
                    ListingIdentityAlias.source == record.source,
                    ListingIdentityAlias.alias_listing_id == alias,
                )
            )
            direct = session.scalar(
                select(ListingRecord).where(
                    ListingRecord.source == record.source,
                    ListingRecord.source_listing_id == alias,
                )
            )
            if existing is None and direct is None:
                session.add(
                    ListingIdentityAlias(
                        listing_id=record.id,
                        source=record.source,
                        alias_listing_id=alias,
                    )
                )

    @staticmethod
    def _alias_is_unambiguous(
        session: Session,
        record: ListingRecord,
        requested_identity: str,
    ) -> bool:
        """Avoid merging two canonical IDs through one lossy fallback identity."""

        if not record.source_listing_id.startswith("fallback-"):
            return requested_identity.startswith("fallback-")
        canonical_aliases = set(
            session.scalars(
                select(ListingIdentityAlias.alias_listing_id).where(
                    ListingIdentityAlias.listing_id == record.id,
                    ~ListingIdentityAlias.alias_listing_id.startswith("fallback-"),
                )
            )
        )
        return not canonical_aliases or requested_identity in canonical_aliases

    @staticmethod
    def _update_record(
        session: Session,
        record: ListingRecord,
        listing: PropertyListing,
        observed_at: datetime,
    ) -> ListingEvent:
        previous = record_to_listing(record)
        listing = listing.model_copy(
            update={
                "source": record.source,
                "source_listing_id": record.source_listing_id,
            }
        )
        record.inventory_origin = MONITORED_ORIGIN
        if observed_at < ensure_utc(record.last_seen_at):
            return detect_listing_event(previous, previous)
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
        record.last_seen_at = max(ensure_utc(record.last_seen_at), observed_at)
        return event
