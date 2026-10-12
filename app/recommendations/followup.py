"""Persistent, buyer-owned follow-up state for known property candidates."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone
from enum import StrEnum

from sqlalchemy import inspect, select

from app.database.conversion import ensure_utc, record_to_listing
from app.database.models import (
    BuyerPropertyFollowup,
    BuyerPropertyNote,
    ListingRecord,
    PropertyClusterMember,
    SharedBuyerMigration,
)
from app.deduplication import ListingSnapshot, select_representative


class FollowupStatus(StrEnum):
    """Shared progress and pre-migration personal states, separate from recommendation class."""

    NEW = "NEW"
    NEEDS_INFO = "NEEDS_INFO"
    CONTACTED = "CONTACTED"
    VIEWING_BOOKED = "VIEWING_BOOKED"
    VIEWED = "VIEWED"
    FAVORITE = "FAVORITE"
    REJECTED = "REJECTED"


_TRANSITIONS = {
    # Buyers may record an action after the fact, so forward steps deliberately
    # permit practical shortcuts (for example an already booked viewing).
    FollowupStatus.NEW: {
        FollowupStatus.NEEDS_INFO,
        FollowupStatus.CONTACTED,
        FollowupStatus.VIEWING_BOOKED,
        FollowupStatus.VIEWED,
        FollowupStatus.FAVORITE,
        FollowupStatus.REJECTED,
    },
    FollowupStatus.NEEDS_INFO: {
        FollowupStatus.CONTACTED,
        FollowupStatus.VIEWING_BOOKED,
        FollowupStatus.VIEWED,
        FollowupStatus.FAVORITE,
        FollowupStatus.REJECTED,
    },
    FollowupStatus.CONTACTED: {
        FollowupStatus.VIEWING_BOOKED,
        FollowupStatus.VIEWED,
        FollowupStatus.FAVORITE,
        FollowupStatus.REJECTED,
    },
    FollowupStatus.VIEWING_BOOKED: {
        FollowupStatus.VIEWED,
        FollowupStatus.FAVORITE,
        FollowupStatus.REJECTED,
    },
    FollowupStatus.VIEWED: {FollowupStatus.FAVORITE, FollowupStatus.REJECTED},
    FollowupStatus.FAVORITE: {FollowupStatus.VIEWED, FollowupStatus.REJECTED},
    FollowupStatus.REJECTED: set(),
}


def allowed_followup_transitions(status: FollowupStatus) -> frozenset[FollowupStatus]:
    """Expose the existing workflow's valid next states for presentation layers."""

    return frozenset(_TRANSITIONS[status])


@dataclass(frozen=True, slots=True)
class FollowupSnapshot:
    """Detached follow-up state suitable for read-only presentation."""

    id: int | None
    listing_id: int
    cluster_id: int | None
    status: FollowupStatus
    created_at: datetime | None
    updated_at: datetime | None
    contacted_at: datetime | None
    viewing_at: datetime | None
    viewed_at: datetime | None
    rejected_at: datetime | None
    favorite_at: datetime | None
    notes: tuple[str, ...] = ()

    @property
    def latest_note(self) -> str | None:
        return self.notes[-1] if self.notes else None


class BuyerFollowupService:
    """Own explicit follow-up mutations; read paths never create default rows."""

    def __init__(self, session_factory) -> None:
        self.session_factory = session_factory

    def get(self, listing_id: int) -> FollowupSnapshot:
        """Return persisted state or a non-persisted NEW default for this candidate."""

        with self.session_factory() as session:
            target = _resolve_target(session, listing_id)
            record = _find_followup(session, target)
            return _snapshot(session, record, target)

    def get_many(self, listing_ids: list[int]) -> dict[int, FollowupSnapshot]:
        """Read states for candidate representatives without changing the database."""

        return {listing_id: self.get(listing_id) for listing_id in listing_ids}

    def list(self) -> list[FollowupSnapshot]:
        """Return only explicitly tracked properties, newest buyer action first."""

        with self.session_factory() as session:
            if not _has_schema(session):
                return []
            records = session.scalars(
                select(BuyerPropertyFollowup).order_by(
                    BuyerPropertyFollowup.updated_at.desc(), BuyerPropertyFollowup.id.desc()
                )
            ).all()
            return [_snapshot(session, record, _target_from_record(record)) for record in records]

    def set_status(
        self,
        listing_id: int,
        status: FollowupStatus,
        *,
        force: bool = False,
        now: datetime | None = None,
    ) -> FollowupSnapshot:
        """Set a manual state after validating the normal buyer workflow transition."""

        timestamp = ensure_utc(now or datetime.now(UTC))
        with self.session_factory.begin() as session:
            if status in {
                FollowupStatus.FAVORITE, FollowupStatus.REJECTED, FollowupStatus.NEEDS_INFO,
            }:
                if inspect(session.get_bind()).has_table("shared_buyer_migration") and (
                    session.get(SharedBuyerMigration, 1) is not None
                ):
                    raise ValueError(
                        "Personal choices require a buyer identity. Use buyer_decisions set "
                        "or followup --user-id; shared workflow cannot be personally rejected."
                    )
            target = _resolve_target(session, listing_id)
            record = _find_followup(session, target)
            current = FollowupStatus.NEW if record is None else FollowupStatus(record.status)
            if record is not None and status is current:
                return _snapshot(session, record, target)
            if status is not current and not force and status not in _TRANSITIONS[current]:
                raise ValueError(
                    f"Invalid transition: {current.value} -> {status.value}. "
                    "Use --force to correct it."
                )
            if record is None:
                record = BuyerPropertyFollowup(
                    listing_id=target.listing_id,
                    cluster_id=target.cluster_id,
                    status=status.value,
                    created_at=timestamp,
                    updated_at=timestamp,
                )
                session.add(record)
                session.flush()
            else:
                record.listing_id = target.listing_id
                record.cluster_id = target.cluster_id
                record.status = status.value
                record.updated_at = timestamp
            _stamp_status(record, status, timestamp)
            return _snapshot(session, record, target)

    def add_note(
        self, listing_id: int, note: str, *, now: datetime | None = None
    ) -> FollowupSnapshot:
        """Append an exact user-entered note, creating a NEW tracking row if needed."""

        if not note.strip():
            raise ValueError("Note must not be empty.")
        timestamp = ensure_utc(now or datetime.now(UTC))
        with self.session_factory.begin() as session:
            target = _resolve_target(session, listing_id)
            record = _find_followup(session, target)
            if record is None:
                record = BuyerPropertyFollowup(
                    listing_id=target.listing_id,
                    cluster_id=target.cluster_id,
                    status=FollowupStatus.NEW.value,
                    created_at=timestamp,
                    updated_at=timestamp,
                )
                session.add(record)
                session.flush()
            else:
                record.updated_at = timestamp
            session.add(BuyerPropertyNote(followup_id=record.id, note=note, created_at=timestamp))
            session.flush()
            return _snapshot(session, record, target)

    def book_viewing(
        self,
        listing_id: int,
        viewing_at: datetime,
        *,
        force: bool = False,
        now: datetime | None = None,
    ) -> FollowupSnapshot:
        """Persist an appointment and move the candidate to VIEWING_BOOKED."""

        snapshot = self.set_status(listing_id, FollowupStatus.VIEWING_BOOKED, force=force, now=now)
        timestamp = ensure_utc(now or datetime.now(UTC))
        with self.session_factory.begin() as session:
            record = session.get(BuyerPropertyFollowup, snapshot.id)
            assert record is not None
            appointment = ensure_utc(viewing_at)
            if record.viewing_at is None or ensure_utc(record.viewing_at) != appointment:
                record.viewing_at = appointment
                record.updated_at = timestamp
            target = _target_from_record(record)
            return _snapshot(session, record, target)


def parse_warsaw_viewing(value: str) -> datetime:
    """Parse a local Warsaw appointment without requiring an external tzdata package.

    Poland follows the EU daylight-saving rule. Ambiguous/nonexistent clock times at
    the two DST transitions are rejected so buyer appointments are never guessed.
    """

    try:
        local = datetime.strptime(value, "%Y-%m-%d %H:%M")
    except ValueError as error:
        raise ValueError("Viewing time must be YYYY-MM-DD HH:MM.") from error
    dst_start = _last_sunday(local.year, 3).replace(hour=2)
    dst_end = _last_sunday(local.year, 10).replace(hour=3)
    if dst_start <= local < dst_start + timedelta(hours=1):
        raise ValueError("Viewing time does not exist during the Warsaw DST change.")
    if dst_end - timedelta(hours=1) <= local < dst_end:
        raise ValueError("Viewing time is ambiguous during the Warsaw DST change.")
    offset = 2 if dst_start <= local < dst_end else 1
    return local.replace(tzinfo=timezone(timedelta(hours=offset), name="Europe/Warsaw"))


def _last_sunday(year: int, month: int) -> datetime:
    """Return midnight on the final Sunday in a month for EU DST calculation."""

    if month == 12:
        following = datetime(year + 1, 1, 1)
    else:
        following = datetime(year, month + 1, 1)
    final_day = following - timedelta(days=1)
    return final_day - timedelta(days=(final_day.weekday() + 1) % 7)


@dataclass(frozen=True, slots=True)
class _Target:
    listing_id: int
    cluster_id: int | None


def _has_schema(session) -> bool:
    return "buyer_property_followups" in inspect(session.get_bind()).get_table_names()


def _resolve_target(session, listing_id: int) -> _Target:
    record = session.get(ListingRecord, listing_id)
    if record is None:
        raise LookupError(f"Listing DB ID not found: {listing_id}")
    if "property_cluster_members" not in inspect(session.get_bind()).get_table_names():
        return _Target(record.id, None)
    membership = session.scalar(
        select(PropertyClusterMember).where(PropertyClusterMember.listing_id == listing_id)
    )
    if membership is None:
        return _Target(record.id, None)
    members = session.scalars(
        select(ListingRecord)
        .join(PropertyClusterMember, PropertyClusterMember.listing_id == ListingRecord.id)
        .where(PropertyClusterMember.cluster_id == membership.cluster_id)
    ).all()
    representative = select_representative(
        [
            ListingSnapshot(item.id, record_to_listing(item), ensure_utc(item.last_seen_at))
            for item in members
        ]
    )
    return _Target(representative.database_id, membership.cluster_id)


def _target_from_record(record: BuyerPropertyFollowup) -> _Target:
    return _Target(record.listing_id, record.cluster_id)


def _find_followup(session, target: _Target) -> BuyerPropertyFollowup | None:
    if not _has_schema(session):
        return None
    if target.cluster_id is not None:
        by_cluster = session.scalar(
            select(BuyerPropertyFollowup).where(
                BuyerPropertyFollowup.cluster_id == target.cluster_id
            )
        )
        if by_cluster is not None:
            return by_cluster
        member_ids = select(PropertyClusterMember.listing_id).where(
            PropertyClusterMember.cluster_id == target.cluster_id
        )
        return session.scalar(
            select(BuyerPropertyFollowup).where(
                BuyerPropertyFollowup.listing_id.in_(member_ids)
            )
        )
    return session.scalar(
        select(BuyerPropertyFollowup).where(
            BuyerPropertyFollowup.listing_id == target.listing_id,
            BuyerPropertyFollowup.cluster_id.is_(None),
        )
    )


def _snapshot(session, record: BuyerPropertyFollowup | None, target: _Target) -> FollowupSnapshot:
    if record is None:
        return FollowupSnapshot(
            None,
            target.listing_id,
            target.cluster_id,
            FollowupStatus.NEW,
            None,
            None,
            None,
            None,
            None,
            None,
            None,
            (),
        )
    notes = tuple(
        session.scalars(
            select(BuyerPropertyNote.note)
            .where(BuyerPropertyNote.followup_id == record.id)
            .order_by(BuyerPropertyNote.created_at, BuyerPropertyNote.id)
        ).all()
    )
    return FollowupSnapshot(
        record.id,
        record.listing_id,
        record.cluster_id,
        FollowupStatus(record.status),
        ensure_utc(record.created_at),
        ensure_utc(record.updated_at),
        ensure_utc(record.contacted_at) if record.contacted_at else None,
        ensure_utc(record.viewing_at) if record.viewing_at else None,
        ensure_utc(record.viewed_at) if record.viewed_at else None,
        ensure_utc(record.rejected_at) if record.rejected_at else None,
        ensure_utc(record.favorite_at) if record.favorite_at else None,
        notes,
    )


def _stamp_status(
    record: BuyerPropertyFollowup, status: FollowupStatus, timestamp: datetime
) -> None:
    if status is FollowupStatus.CONTACTED and record.contacted_at is None:
        record.contacted_at = timestamp
    elif status is FollowupStatus.VIEWED and record.viewed_at is None:
        record.viewed_at = timestamp
    elif status is FollowupStatus.FAVORITE and record.favorite_at is None:
        record.favorite_at = timestamp
    elif status is FollowupStatus.REJECTED and record.rejected_at is None:
        record.rejected_at = timestamp
