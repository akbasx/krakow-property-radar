"""Independent buyer choices on the existing stable physical-property identity."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum

from sqlalchemy import func, inspect, or_, select

from app.database.conversion import ensure_utc, record_to_listing
from app.database.models import (
    BuyerDecisionRecord,
    BuyerPropertyFollowup,
    BuyerViewingEvaluation,
    ListingRecord,
    PropertyClusterMember,
    SharedBuyerMigration,
)
from app.deduplication import ListingSnapshot, select_representative
from app.recommendations.followup import _find_followup, _resolve_target


class BuyerDecision(StrEnum):
    INTERESTED = "INTERESTED"
    REJECTED = "REJECTED"
    NEEDS_INFO = "NEEDS_INFO"


class DecisionFilter(StrEnum):
    INTERESTED = "interested"
    REJECTED = "rejected"
    UNDECIDED = "undecided"
    SHARED = "shared"
    WAITING = "waiting"
    TO_DECIDE = "to-decide"
    CONFLICT = "conflict"


def validate_buyer_id(value: int) -> int:
    if type(value) is not int or not 0 < value <= 2**63 - 1:
        raise ValueError("Buyer identity must be a positive 64-bit Telegram user ID.")
    return value


@dataclass(frozen=True, slots=True)
class DecisionSnapshot:
    listing_id: int
    # Only currently configured buyers participate in presentation and consensus.
    choices: tuple[tuple[int, BuyerDecision | None], ...]

    def decision_for(self, user_id: int) -> BuyerDecision | None:
        return dict(self.choices).get(user_id)

    @property
    def all_interested(self) -> bool:
        return bool(self.choices) and all(
            decision is BuyerDecision.INTERESTED for _, decision in self.choices
        )

    @property
    def conflicting(self) -> bool:
        values = {decision for _, decision in self.choices}
        return BuyerDecision.INTERESTED in values and BuyerDecision.REJECTED in values


class BuyerDecisionService:
    """Read choices in batches; mutation always requires the acting buyer's identity."""

    def __init__(self, session_factory, active_buyer_ids: Sequence[int]) -> None:
        self.session_factory = session_factory
        self.active_buyer_ids = tuple(sorted({validate_buyer_id(i) for i in active_buyer_ids}))
        if not self.active_buyer_ids:
            raise ValueError("At least one active buyer is required.")

    def is_ready(self) -> bool:
        """Read the explicit migration receipt without migrating legacy state."""

        with self.session_factory() as session:
            return inspect(session.get_bind()).has_table("shared_buyer_migration") and (
                session.get(SharedBuyerMigration, 1) is not None
            )

    def require_ready(self) -> None:
        if not self.is_ready():
            raise ValueError("Run the explicit shared-buyer legacy migration before controls.")

    def get(self, listing_id: int) -> DecisionSnapshot:
        return self.get_many([listing_id])[listing_id]

    def get_many(self, listing_ids: Sequence[int]) -> dict[int, DecisionSnapshot]:
        """Resolve confirmed clusters and read all personal choices in bounded queries.

        Multiple pre-existing follow-ups in a newly joined cluster require review;
        arbitrarily selecting one could silently discard a buyer's decision.
        """

        if not listing_ids:
            return {}
        with self.session_factory() as session:
            records = session.scalars(
                select(ListingRecord).where(ListingRecord.id.in_(listing_ids))
            ).all()
            if {r.id for r in records} != set(listing_ids):
                raise LookupError("Listing DB ID not found.")
            memberships = session.scalars(
                select(PropertyClusterMember).where(
                    PropertyClusterMember.listing_id.in_(listing_ids)
                )
            ).all()
            clusters = {m.cluster_id for m in memberships}
            members = (
                session.scalars(
                    select(PropertyClusterMember).where(
                        PropertyClusterMember.cluster_id.in_(clusters)
                    )
                ).all()
                if clusters
                else []
            )
            member_ids = {m.listing_id for m in members} | set(listing_ids)
            all_records = session.scalars(
                select(ListingRecord).where(ListingRecord.id.in_(member_ids))
            ).all()
            by_id = {r.id: r for r in all_records}
            group_ids: dict[int, set[int]] = {}
            for member in members:
                group_ids.setdefault(member.cluster_id, set()).add(member.listing_id)
            representatives = {
                cluster: select_representative(
                    [
                        ListingSnapshot(
                            i, record_to_listing(by_id[i]), ensure_utc(by_id[i].last_seen_at)
                        )
                        for i in ids
                    ]
                ).database_id
                for cluster, ids in group_ids.items()
            }
            cluster_by_id = {m.listing_id: m.cluster_id for m in memberships}
            followups = session.scalars(
                select(BuyerPropertyFollowup).where(
                    or_(
                        BuyerPropertyFollowup.listing_id.in_(member_ids),
                        BuyerPropertyFollowup.cluster_id.in_(clusters),
                    )
                )
            ).all()
            decisions = (
                session.scalars(
                    select(BuyerDecisionRecord).where(
                        BuyerDecisionRecord.followup_id.in_([f.id for f in followups]),
                        BuyerDecisionRecord.telegram_user_id.in_(self.active_buyer_ids),
                    )
                ).all()
                if followups
                else []
            )
            by_followup: dict[int, dict[int, BuyerDecision]] = {}
            followup_by_id = {f.id: f for f in followups}
            followup_by_listing = {f.listing_id: f.id for f in followups}
            followup_by_cluster = {
                f.cluster_id: f.id for f in followups if f.cluster_id is not None
            }
            for decision in decisions:
                by_followup.setdefault(decision.followup_id, {})[decision.telegram_user_id] = (
                    BuyerDecision(decision.decision)
                )
            result = {}
            for listing_id in listing_ids:
                cluster = cluster_by_id.get(listing_id)
                ids = group_ids[cluster] if cluster is not None else {listing_id}
                matches = {followup_by_listing[i] for i in ids if i in followup_by_listing}
                if cluster is not None and cluster in followup_by_cluster:
                    matches.add(followup_by_cluster[cluster])
                if len(matches) > 1:
                    raise ValueError("Multiple follow-ups in confirmed cluster; review before use.")
                followup = followup_by_id[next(iter(matches))] if matches else None
                choices = by_followup.get(followup.id, {}) if followup else {}
                result[listing_id] = DecisionSnapshot(
                    representatives[cluster] if cluster is not None else listing_id,
                    tuple((buyer, choices.get(buyer)) for buyer in self.active_buyer_ids),
                )
            return result

    def set_decision(
        self, listing_id: int, user_id: int, decision: BuyerDecision, *, now: datetime | None = None
    ) -> DecisionSnapshot:
        """Upsert only this buyer's row; repeating a choice retains its timestamps."""

        validate_buyer_id(user_id)
        if user_id not in self.active_buyer_ids:
            raise ValueError("Buyer is not active.")
        decision = BuyerDecision(decision)
        self.require_ready()
        # Validate cluster ambiguity before a write, using the same batch read as rendering.
        self.get(listing_id)
        timestamp = ensure_utc(now or datetime.now(UTC))
        with self.session_factory.begin() as session:
            target = _resolve_target(session, listing_id)
            followup = _find_followup(session, target)
            if followup is None:
                followup = BuyerPropertyFollowup(
                    listing_id=target.listing_id,
                    cluster_id=target.cluster_id,
                    status="NEW",
                    created_at=timestamp,
                    updated_at=timestamp,
                )
                session.add(followup)
                session.flush()
            record = session.scalar(
                select(BuyerDecisionRecord).where(
                    BuyerDecisionRecord.followup_id == followup.id,
                    BuyerDecisionRecord.telegram_user_id == user_id,
                )
            )
            if record is None:
                session.add(
                    BuyerDecisionRecord(
                        followup_id=followup.id,
                        telegram_user_id=user_id,
                        decision=decision.value,
                        created_at=timestamp,
                        updated_at=timestamp,
                    )
                )
            elif record.decision != decision.value:
                record.decision = decision.value
                record.updated_at = timestamp
        return self.get(listing_id)

    def query(
        self,
        filter_: DecisionFilter,
        *,
        user_id: int | None = None,
        listing_ids: Sequence[int] | None = None,
    ) -> list[DecisionSnapshot]:
        """Return canonical candidates; no personal rejection changes global eligibility."""

        self.require_ready()
        filter_ = DecisionFilter(filter_)
        if filter_ not in {DecisionFilter.SHARED, DecisionFilter.CONFLICT}:
            if user_id not in self.active_buyer_ids or type(user_id) is not int:
                raise ValueError("An active buyer identity is required for this filter.")
        if listing_ids is None:
            with self.session_factory() as session:
                statement = select(BuyerPropertyFollowup.listing_id).join(BuyerDecisionRecord)
                if filter_ in {
                    DecisionFilter.INTERESTED,
                    DecisionFilter.REJECTED,
                    DecisionFilter.WAITING,
                }:
                    choice = (
                        BuyerDecision.REJECTED
                        if filter_ is DecisionFilter.REJECTED
                        else BuyerDecision.INTERESTED
                    )
                    statement = statement.where(
                        BuyerDecisionRecord.telegram_user_id == user_id,
                        BuyerDecisionRecord.decision == choice.value,
                    )
                elif filter_ is DecisionFilter.SHARED:
                    statement = (
                        statement.where(
                            BuyerDecisionRecord.telegram_user_id.in_(self.active_buyer_ids),
                            BuyerDecisionRecord.decision == BuyerDecision.INTERESTED.value,
                        )
                        .group_by(BuyerPropertyFollowup.id)
                        .having(func.count(BuyerDecisionRecord.id) == len(self.active_buyer_ids))
                    )
                elif filter_ is DecisionFilter.CONFLICT:
                    statement = (
                        statement.where(
                            BuyerDecisionRecord.telegram_user_id.in_(self.active_buyer_ids),
                            BuyerDecisionRecord.decision.in_(["INTERESTED", "REJECTED"]),
                        )
                        .group_by(BuyerPropertyFollowup.id)
                        .having(func.count(func.distinct(BuyerDecisionRecord.decision)) == 2)
                    )
                else:
                    # Include never-tracked listings when asking who has yet to decide.
                    statement = select(ListingRecord.id)
                listing_ids = session.scalars(statement).all()
        snapshots = self.get_many(listing_ids)
        unique = {s.listing_id: s for s in snapshots.values()}
        return [s for _, s in sorted(unique.items()) if _matches(s, filter_, user_id)]


def _matches(snapshot: DecisionSnapshot, filter_: DecisionFilter, user_id: int | None) -> bool:
    own = snapshot.decision_for(user_id)
    others = [d for buyer, d in snapshot.choices if buyer != user_id]
    return {
        DecisionFilter.INTERESTED: own is BuyerDecision.INTERESTED,
        DecisionFilter.REJECTED: own is BuyerDecision.REJECTED,
        DecisionFilter.UNDECIDED: own is None,
        DecisionFilter.SHARED: snapshot.all_interested,
        DecisionFilter.WAITING: own is BuyerDecision.INTERESTED and any(d is None for d in others),
        DecisionFilter.TO_DECIDE: own is None and BuyerDecision.INTERESTED in others,
        DecisionFilter.CONFLICT: snapshot.conflicting,
    }[filter_]


def format_decisions(snapshot: DecisionSnapshot, labels: Mapping[int, str] | None = None) -> str:
    """Compact plain text safe for callback text, keyboard labels and command replies."""

    labels = labels or {}
    texts = {
        BuyerDecision.INTERESTED: "Interested",
        BuyerDecision.REJECTED: "Reject",
        BuyerDecision.NEEDS_INFO: "Need info",
        None: "No decision yet",
    }
    lines = [
        f"{labels.get(buyer) or f'Buyer {index}'}: {texts[decision]}"
        for index, (buyer, decision) in enumerate(snapshot.choices, 1)
    ]
    if snapshot.all_interested:
        lines.append("Both interested" if len(snapshot.choices) == 2 else "All buyers interested")
    elif snapshot.conflicting:
        lines.append("Different decisions")
    return "\n".join(lines)


def migrate_legacy_decisions(session_factory, primary_buyer_id: int | None = None) -> int:
    """Explicit, atomic, rerunnable data migration; schema initialization alone never assigns users.

    Current personal statuses win over historical stamps. On operational rows only,
    a sole favorite/rejected stamp preserves the one provable personal preference.
    Both stamps are ambiguous because legacy timestamps recorded only first occurrences.
    Unstamped past NEEDS_INFO cannot be reconstructed and is never guessed.
    """

    if primary_buyer_id is not None:
        validate_buyer_id(primary_buyer_id)
    with session_factory.begin() as session:
        receipt = session.get(SharedBuyerMigration, 1)
        if receipt is not None:
            if primary_buyer_id is not None and receipt.primary_buyer_id not in {
                None,
                primary_buyer_id,
            }:
                raise ValueError("Legacy decisions already belong to a different primary buyer.")
            return 0
        records = session.scalars(select(BuyerPropertyFollowup)).all()
        personal = {
            "FAVORITE": BuyerDecision.INTERESTED,
            "REJECTED": BuyerDecision.REJECTED,
            "NEEDS_INFO": BuyerDecision.NEEDS_INFO,
        }
        legacy = []
        for record in records:
            if record.status in personal:
                decision = personal[record.status]
                stamp = {"FAVORITE": record.favorite_at, "REJECTED": record.rejected_at}.get(
                    record.status
                ) or record.updated_at
                legacy.append((record, decision, stamp))
            else:
                history = [
                    (ensure_utc(t), d)
                    for t, d in (
                        (record.favorite_at, BuyerDecision.INTERESTED),
                        (record.rejected_at, BuyerDecision.REJECTED),
                    )
                    if t is not None
                ]
                if history:
                    # First-occurrence stamps cannot order later forced reopenings.
                    if len(history) == 2:
                        raise ValueError(
                            "Ambiguous legacy decision timestamps; review before migration."
                        )
                    stamp, decision = history[0]
                    legacy.append((record, decision, stamp))
        if legacy and primary_buyer_id is None:
            raise ValueError("Legacy personal decisions require TELEGRAM_PRIMARY_BUYER_ID.")
        viewed_ids = set(session.scalars(select(BuyerViewingEvaluation.followup_id)).all())
        for record, decision, stamp in legacy:
            existing = session.scalar(
                select(BuyerDecisionRecord).where(
                    BuyerDecisionRecord.followup_id == record.id,
                    BuyerDecisionRecord.telegram_user_id == primary_buyer_id,
                )
            )
            if existing is not None:
                raise ValueError(
                    "Existing personal choice without migration receipt; review required."
                )
            session.add(
                BuyerDecisionRecord(
                    followup_id=record.id,
                    telegram_user_id=primary_buyer_id,
                    decision=decision.value,
                    created_at=record.created_at,
                    updated_at=stamp,
                )
            )
            if record.status in personal:
                record.status = (
                    "VIEWED"
                    if record.viewed_at is not None or record.id in viewed_ids
                    else "VIEWING_BOOKED"
                    if record.viewing_at is not None
                    else "CONTACTED"
                    if record.contacted_at is not None
                    else "NEW"
                )
        session.add(
            SharedBuyerMigration(
                id=1,
                primary_buyer_id=primary_buyer_id,
                migrated_at=datetime.now(UTC),
            )
        )
        return len(legacy)
