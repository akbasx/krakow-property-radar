"""Conservative, explainable cross-source property duplicate clustering."""

import json
import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum

from sqlalchemy import delete, func, or_, select

from app.database.conversion import ensure_utc, record_to_listing
from app.database.models import (
    ListingIdentityAlias,
    ListingRecord,
    PropertyCluster,
    PropertyClusterMember,
)
from app.models.property_listing import PropertyListing

AUTO_CLUSTER_MIN_SCORE = 70
AREA_TOLERANCE_M2 = 0.5
PRICE_RELATIVE_TOLERANCE = 0.02
SAME_SOURCE_REVIEW_AREA_TOLERANCE_M2 = 0.2
SAME_SOURCE_REVIEW_PRICE_TOLERANCE = 0.01
POSSIBLE_DUPLICATE_GUARD_SCORE = 75
_TITLE_NOISE = {
    "apartament", "dom", "mieszkanie", "na", "nowe", "oferta", "pokoj", "pokoje",
    "sprzedaz", "w", "z", "krakow",
}


class MatchType(StrEnum):
    EXACT = "EXACT"
    PROBABLE = "PROBABLE"
    POSSIBLE = "POSSIBLE"
    NO_MATCH = "NO_MATCH"


class ConfirmedClusterState(StrEnum):
    VALID = "VALID"
    STALE = "STALE"


@dataclass(frozen=True, slots=True)
class DuplicateAssessment:
    match_type: MatchType
    score: int
    positive_evidence: tuple[str, ...]
    conflicts: tuple[str, ...]

    @property
    def auto_cluster(self) -> bool:
        return self.match_type in {MatchType.EXACT, MatchType.PROBABLE}


@dataclass(frozen=True, slots=True)
class ListingSnapshot:
    database_id: int
    listing: PropertyListing
    last_seen_at: datetime


@dataclass(frozen=True, slots=True)
class ClusterAssignment:
    cluster_id: int
    cross_source_duplicate: bool
    assessment: DuplicateAssessment


@dataclass(frozen=True, slots=True)
class PossibleDuplicateCandidate:
    """A read-only review candidate, deliberately separate from a cluster."""

    listing_a: ListingSnapshot
    listing_b: ListingSnapshot
    assessment: DuplicateAssessment
    listing_a_cluster_id: int | None
    listing_b_cluster_id: int | None


@dataclass(frozen=True, slots=True)
class ConfirmedClusterAudit:
    cluster_id: int
    members: tuple[ListingSnapshot, ...]
    pairwise_assessments: tuple[tuple[int, int, DuplicateAssessment], ...]
    state: ConfirmedClusterState


@dataclass(frozen=True, slots=True)
class ReconciliationPlan:
    existing_groups: tuple[tuple[int, tuple[int, ...]], ...]
    computed_groups: tuple[tuple[int, ...], ...]
    unchanged_cluster_ids: tuple[int, ...]
    cluster_ids_to_delete: tuple[int, ...]
    groups_to_create: tuple[tuple[int, ...], ...]
    membership_removals: int
    membership_additions: int
    refreshed_cluster_ids: tuple[int, ...]


def normalize_text(value: str) -> str:
    value = unicodedata.normalize("NFKD", value.casefold())
    value = "".join(char for char in value if not unicodedata.combining(char))
    return re.sub(r"[^a-z0-9]+", " ", value).strip()


def compare_listings(a: PropertyListing, b: PropertyListing) -> DuplicateAssessment:
    """Compare two source records using tight structured tolerances."""

    if a.source == b.source and a.source_listing_id == b.source_listing_id:
        return DuplicateAssessment(MatchType.EXACT, 100, ("same source listing ID",), ())
    same_source = a.source == b.source
    conflicts: list[str] = []
    evidence: list[str] = []
    if a.property_type is not b.property_type:
        conflicts.append("property type differs")
    if normalize_text(a.city) != normalize_text(b.city):
        conflicts.append("city differs")
    area_difference = abs(a.area_m2 - b.area_m2)
    if area_difference > AREA_TOLERANCE_M2:
        conflicts.append(f"area differs by {area_difference:.2f} m²")
    if a.rooms != b.rooms:
        conflicts.append("room count differs")
    if a.floor is not None and b.floor is not None and a.floor != b.floor:
        conflicts.append("floor differs")
    if (
        a.construction_year is not None
        and b.construction_year is not None
        and abs(a.construction_year - b.construction_year) > 1
    ):
        conflicts.append("construction year differs")
    if a.street and b.street and _normalize_street(a.street) != _normalize_street(b.street):
        conflicts.append("street differs")
    if same_source:
        if a.district and b.district and normalize_text(a.district) != normalize_text(b.district):
            conflicts.append("district differs")
        for field in ("has_parking", "has_garden", "has_balcony", "has_terrace"):
            first, second = getattr(a, field), getattr(b, field)
            if first is not None and second is not None and first != second:
                conflicts.append(f"{field} differs")
    if conflicts:
        return DuplicateAssessment(MatchType.NO_MATCH, 0, (), tuple(conflicts))

    score = 10
    evidence.extend(("same property type", "same city"))
    score += 15
    if area_difference <= 0.1:
        score += 25
        evidence.append("area within 0.1 m²")
    else:
        score += 20
        evidence.append("area within 0.5 m²")
    score += 15
    evidence.append("same room count")
    # Price is corroborating evidence, not an independent identity signal: nearby
    # new-build units can share price, area, room count, city, and property type.
    has_independent_identity_signal = False
    if a.floor is not None and b.floor is not None:
        score += 10
        has_independent_identity_signal = True
        evidence.append("same floor")
    if a.construction_year is not None and b.construction_year is not None:
        score += 8
        has_independent_identity_signal = True
        evidence.append("compatible construction year")
    if a.district and b.district and normalize_text(a.district) == normalize_text(b.district):
        score += 8
        has_independent_identity_signal = True
        evidence.append("same district")
    same_street = bool(
        a.street
        and b.street
        and _normalize_street(a.street) == _normalize_street(b.street)
    )
    if same_street:
        score += 20
        has_independent_identity_signal = True
        evidence.append("same street")
    price_delta = abs(a.price_pln - b.price_pln) / max(a.price_pln, b.price_pln)
    if price_delta == 0:
        score += 10
        evidence.append("same price")
    elif price_delta <= PRICE_RELATIVE_TOLERANCE:
        score += 6
        evidence.append("price within 2%")
    shared_tokens = _distinctive_title_tokens(a.title) & _distinctive_title_tokens(b.title)
    if len(shared_tokens) >= 2:
        score += min(10, len(shared_tokens) * 2)
        evidence.append("shared distinctive title terms")

    if same_source:
        location = _shared_visible_location(a, b)
        if not (
            location
            and normalize_text(a.title) == normalize_text(b.title)
            and len(shared_tokens) >= 2
            and area_difference <= SAME_SOURCE_REVIEW_AREA_TOLERANCE_M2
            and price_delta <= SAME_SOURCE_REVIEW_PRICE_TOLERANCE
        ):
            return DuplicateAssessment(
                MatchType.NO_MATCH, 0, (), ("distinct identities from the same source",)
            )
        evidence.extend(("same visible location", "same normalized title"))
        # Distinct same-source IDs may be separate units in one development.
        # They are review context only, regardless of the similarity score.
        return DuplicateAssessment(MatchType.POSSIBLE, min(score + 12, 100), tuple(evidence), ())

    if same_street and score >= 85:
        match_type = MatchType.EXACT
    elif score >= AUTO_CLUSTER_MIN_SCORE and has_independent_identity_signal:
        match_type = MatchType.PROBABLE
    elif score >= 50:
        match_type = MatchType.POSSIBLE
    else:
        match_type = MatchType.NO_MATCH
    return DuplicateAssessment(match_type, min(score, 100), tuple(evidence), ())


def _distinctive_title_tokens(title: str) -> set[str]:
    return {
        token for token in normalize_text(title).split()
        if len(token) >= 4 and token not in _TITLE_NOISE and not token.isdigit()
    }


def _normalize_street(value: str) -> str:
    """Normalize a street while ignoring the common Polish ``ul.`` prefix."""

    return re.sub(r"^ul\s+", "", normalize_text(value))


def _shared_visible_location(a: PropertyListing, b: PropertyListing) -> str | None:
    """Use only a clear listing-location line, never arbitrary description text."""

    def location_line(listing: PropertyListing) -> str | None:
        line = (listing.description or "").split("\n", 1)[0].strip()
        normalized = normalize_text(line)
        if "," not in line or len(line) > 160 or normalize_text(listing.city) not in normalized:
            return None
        return normalized

    first, second = location_line(a), location_line(b)
    return first if first and first == second else None


def find_possible_duplicates(
    listings: list[ListingSnapshot],
    *,
    cluster_ids_by_listing_id: Mapping[int, int] | None = None,
    listing_id: int | None = None,
    listing_ids: set[int] | None = None,
    min_score: int = 0,
    include_same_source: bool = True,
) -> list[PossibleDuplicateCandidate]:
    """Return review-only POSSIBLE pairs from a coarse, deterministic prefilter."""

    cluster_ids_by_listing_id = cluster_ids_by_listing_id or {}
    candidates: list[PossibleDuplicateCandidate] = []
    # These are mandatory prefilter conditions, not new similarity heuristics.
    # Normalize once per observation and sweep area within each exact cohort.
    cohorts = {}
    for item in listings:
        listing = item.listing
        key = (listing.property_type, normalize_text(listing.city), listing.rooms)
        cohorts.setdefault(key, []).append(item)
    for cohort in cohorts.values():
        ordered = sorted(cohort, key=lambda item: (item.listing.area_m2, item.database_id))
        for index, left in enumerate(ordered):
            for second_index in range(index + 1, len(ordered)):
                right = ordered[second_index]
                if abs(left.listing.area_m2 - right.listing.area_m2) > AREA_TOLERANCE_M2:
                    break
                # Preserve the original argument/evidence orientation, regardless
                # of area order. Equal infinities retain the prefilter's behavior.
                first, second = sorted((left, right), key=lambda item: item.database_id)
                if listing_ids is not None and not (
                    first.database_id in listing_ids or second.database_id in listing_ids
                ):
                    continue
                if listing_id is not None and listing_id not in {
                    first.database_id,
                    second.database_id,
                }:
                    continue
                if not include_same_source and first.listing.source == second.listing.source:
                    continue
                if not _is_possible_prefilter_match(first.listing, second.listing):
                    continue
                first_cluster_id = cluster_ids_by_listing_id.get(first.database_id)
                second_cluster_id = cluster_ids_by_listing_id.get(second.database_id)
                if first_cluster_id is not None and first_cluster_id == second_cluster_id:
                    continue
                assessment = compare_listings(first.listing, second.listing)
                if (
                    assessment.match_type is MatchType.POSSIBLE
                    and assessment.score >= min_score
                ):
                    candidates.append(
                        PossibleDuplicateCandidate(
                            first,
                            second,
                            assessment,
                            first_cluster_id,
                            second_cluster_id,
                        )
                    )
    return sorted(
        candidates,
        key=lambda item: (
            -item.assessment.score,
            -len(item.assessment.positive_evidence),
            len(item.assessment.conflicts),
            item.listing_a.database_id,
            item.listing_b.database_id,
        ),
    )


def group_possible_duplicates(
    listings: list[ListingSnapshot],
    *,
    min_score: int = POSSIBLE_DUPLICATE_GUARD_SCORE,
) -> list[list[ListingSnapshot]]:
    """Build transient complete-link groups from high-similarity POSSIBLE pairs."""

    pairs = find_possible_duplicates(
        listings, min_score=min_score, include_same_source=False
    )
    return _group_duplicate_pairs(listings, [
        (pair.listing_a.database_id, pair.listing_b.database_id) for pair in pairs
    ])


def recommendation_duplicate(a: PropertyListing, b: PropertyListing) -> bool:
    """Strong presentation evidence, without changing identities or NEW policy.

    District/floor alone and developer marketing templates do not identify a unit.
    Exact numbers corroborate a street/floor cross-post or an older resale advert
    with identical title, visible location and building details.
    """

    assessment = compare_listings(a, b)
    if assessment.conflicts or assessment.match_type is MatchType.NO_MATCH:
        return False
    if a.transaction_type != b.transaction_type:
        return False
    if a.price_pln != b.price_pln or a.area_m2 != b.area_m2:
        return False
    for field in ("has_parking", "has_garden", "has_balcony", "has_terrace", "total_floors"):
        first, second = getattr(a, field), getattr(b, field)
        if first is not None and second is not None and first != second:
            return False
    same_floor = a.floor is not None and a.floor == b.floor
    same_street = bool(
        a.street and b.street and _normalize_street(a.street) == _normalize_street(b.street)
    )
    if a.source != b.source:
        return same_street and same_floor and assessment.auto_cluster
    return bool(
        assessment.match_type is MatchType.POSSIBLE
        and same_floor
        and a.total_floors is not None and a.total_floors == b.total_floors
        and a.construction_year is not None and a.construction_year == b.construction_year
        and a.construction_year < min(a.fetched_at.year, b.fetched_at.year) - 2
        and a.market_type != "primary" and b.market_type != "primary"
        and normalize_text(a.title) == normalize_text(b.title)
        and _shared_visible_location(a, b)
        and normalize_text(a.description or "") == normalize_text(b.description or "")
    )


def group_recommendation_duplicates(
    listings: list[ListingSnapshot],
) -> list[list[ListingSnapshot]]:
    """Recheck current eligible representations, including split stored clusters."""

    cohorts = {}
    for item in listings:
        listing = item.listing
        key = (
            listing.property_type, normalize_text(listing.city), listing.rooms,
            listing.area_m2, listing.price_pln,
        )
        cohorts.setdefault(key, []).append(item)
    pairs = []
    for cohort in cohorts.values():
        for index, first in enumerate(cohort):
            for second in cohort[index + 1:]:
                if recommendation_duplicate(first.listing, second.listing):
                    pairs.append((first.database_id, second.database_id))
    return _group_duplicate_pairs(listings, pairs)


def _group_duplicate_pairs(listings, pairs):
    """Retain complete-link and ambiguity protection for both read-only passes."""

    compatible = {}
    for first, second in pairs:
        compatible.setdefault(first, set()).add(second)
        compatible.setdefault(second, set()).add(first)
    groups: list[list[ListingSnapshot]] = []
    group_by_member = {}
    for item in sorted(listings, key=lambda snapshot: snapshot.database_id):
        neighbours = compatible.get(item.database_id, set())
        # Every matching group's members must be neighbours. Only those groups
        # can pass complete-link, retaining ambiguity and original group order.
        candidate_groups = sorted({
            group_by_member[database_id]
            for database_id in neighbours if database_id in group_by_member
        })
        matches = [
            index for index in candidate_groups
            if all(member.database_id in neighbours for member in groups[index])
        ]
        if len(matches) == 1:
            group_index = matches[0]
            groups[group_index].append(item)
        else:
            group_index = len(groups)
            groups.append([item])
        group_by_member[item.database_id] = group_index
    return groups


def _is_possible_prefilter_match(a: PropertyListing, b: PropertyListing) -> bool:
    """Avoid full comparison for records that cannot become useful review pairs."""

    if a.property_type is not b.property_type:
        return False
    if normalize_text(a.city) != normalize_text(b.city):
        return False
    if a.rooms != b.rooms or abs(a.area_m2 - b.area_m2) > AREA_TOLERANCE_M2:
        return False
    price_delta = abs(a.price_pln - b.price_pln) / max(a.price_pln, b.price_pln)
    if a.source == b.source:
        return (
            a.source_listing_id != b.source_listing_id
            and abs(a.area_m2 - b.area_m2) <= SAME_SOURCE_REVIEW_AREA_TOLERANCE_M2
            and price_delta <= SAME_SOURCE_REVIEW_PRICE_TOLERANCE
            and bool(_shared_visible_location(a, b))
            and normalize_text(a.title) == normalize_text(b.title)
            and len(_distinctive_title_tokens(a.title)) >= 2
        )
    return price_delta <= 0.03


def audit_confirmed_clusters(
    listings: list[ListingSnapshot], cluster_ids_by_listing_id: Mapping[int, int]
) -> list[ConfirmedClusterAudit]:
    """Assess persisted multi-member clusters against the current matcher."""

    by_id = {item.database_id: item for item in listings}
    grouped: dict[int, list[ListingSnapshot]] = {}
    for listing_id, cluster_id in cluster_ids_by_listing_id.items():
        if listing_id in by_id:
            grouped.setdefault(cluster_id, []).append(by_id[listing_id])
    audits = []
    for cluster_id, members in sorted(grouped.items()):
        members = sorted(members, key=lambda item: item.database_id)
        if len(members) < 2:
            continue
        assessments = tuple(
            (
                first.database_id,
                second.database_id,
                compare_listings(first.listing, second.listing),
            )
            for index, first in enumerate(members)
            for second in members[index + 1:]
        )
        state = (
            ConfirmedClusterState.VALID
            if all(assessment.auto_cluster for _, _, assessment in assessments)
            else ConfirmedClusterState.STALE
        )
        audits.append(
            ConfirmedClusterAudit(cluster_id, tuple(members), assessments, state)
        )
    return audits


def build_reconciliation_plan(
    listings: list[ListingSnapshot], cluster_ids_by_listing_id: Mapping[int, int]
) -> ReconciliationPlan:
    """Plan a deterministic current-matcher rebuild without changing persistence."""

    existing: dict[int, tuple[int, ...]] = {}
    for listing_id, cluster_id in cluster_ids_by_listing_id.items():
        existing.setdefault(cluster_id, ())
        existing[cluster_id] = tuple(sorted((*existing[cluster_id], listing_id)))
    existing_groups = tuple(sorted(existing.items()))
    computed_groups = tuple(
        tuple(item.database_id for item in group)
        for group in _compute_complete_link_clusters(listings)
    )
    available_by_group = {members: cluster_id for cluster_id, members in existing_groups}
    unchanged = []
    created = []
    for members in computed_groups:
        cluster_id = available_by_group.pop(members, None)
        if cluster_id is None:
            created.append(members)
        else:
            unchanged.append(cluster_id)
    deleted = tuple(sorted(available_by_group.values()))
    removals = sum(
        len(members)
        for cluster_id, members in existing_groups
        if cluster_id in deleted
    )
    return ReconciliationPlan(
        existing_groups,
        computed_groups,
        tuple(sorted(unchanged)),
        deleted,
        tuple(created),
        removals,
        sum(map(len, created)),
        tuple(sorted(unchanged)),
    )


def _compute_complete_link_clusters(
    listings: list[ListingSnapshot],
) -> list[list[ListingSnapshot]]:
    clusters: list[list[ListingSnapshot]] = []
    for item in sorted(listings, key=lambda snapshot: snapshot.database_id):
        matches = [
            cluster
            for cluster in clusters
            if all(
                compare_listings(item.listing, member.listing).auto_cluster
                for member in cluster
            )
        ]
        if len(matches) == 1:
            matches[0].append(item)
        else:
            clusters.append([item])
    return clusters


def completeness_score(listing: PropertyListing) -> int:
    fields = (
        listing.street, listing.neighbourhood, listing.district, listing.floor,
        listing.total_floors, listing.construction_year, listing.has_parking,
        listing.has_garden, listing.has_balcony, listing.has_terrace,
    )
    return sum(value is not None for value in fields)


def select_representative(items: list[ListingSnapshot]) -> ListingSnapshot:
    """Favor completeness, then freshness, then the lowest stable database ID."""

    if not items:
        raise ValueError("Cannot select a representative from an empty cluster.")
    return max(
        items,
        key=lambda item: (
            completeness_score(item.listing),
            ensure_utc(item.last_seen_at).timestamp(),
            -item.database_id,
        ),
    )


class ClusterService:
    def __init__(self, session_factory) -> None:
        self.session_factory = session_factory

    def assign_listing(self, source: str, source_listing_id: str) -> ClusterAssignment:
        """Attach one persisted listing without ever merging existing clusters."""

        with self.session_factory.begin() as session:
            record = session.scalar(select(ListingRecord).where(
                ListingRecord.source == source,
                ListingRecord.source_listing_id == source_listing_id,
            ))
            if record is None:
                record = session.scalar(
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
            if record is None:
                raise LookupError("Listing must be persisted before cluster assignment.")
            existing = session.scalar(select(PropertyClusterMember).where(
                PropertyClusterMember.listing_id == record.id
            ))
            if existing is not None:
                return ClusterAssignment(
                    existing.cluster_id,
                    self._cluster_size(session, existing.cluster_id) > 1,
                    DuplicateAssessment(MatchType.EXACT, 100, ("existing membership",), ()),
                )

            listing = record_to_listing(record)
            candidate_clusters: list[tuple[int, DuplicateAssessment]] = []
            # These are mandatory matcher conditions, never similarity heuristics.
            # Identity equality is handled above; the source identity is unique.
            compatible_fields = (
                ListingRecord.property_type == record.property_type,
                ListingRecord.rooms == record.rooms,
                or_(
                    func.abs(ListingRecord.area_m2 - record.area_m2) <= AREA_TOLERANCE_M2,
                    # The model accepts infinity: Python's inf - inf is NaN and
                    # does not produce an area conflict. SQL NULL needs this arm.
                    ListingRecord.area_m2 == record.area_m2,
                ),
            )
            candidate_ids = (
                select(PropertyClusterMember.cluster_id)
                .join(ListingRecord, ListingRecord.id == PropertyClusterMember.listing_id)
                .where(*compatible_fields)
            )
            # Load ALL members of each candidate cluster. Filtering members here
            # would incorrectly admit stale or only partially compatible groups.
            rows = session.execute(
                select(PropertyClusterMember.cluster_id, ListingRecord)
                .join(ListingRecord, ListingRecord.id == PropertyClusterMember.listing_id)
                .join(PropertyCluster, PropertyCluster.id == PropertyClusterMember.cluster_id)
                .where(PropertyClusterMember.cluster_id.in_(candidate_ids))
                .order_by(PropertyClusterMember.cluster_id, PropertyClusterMember.id)
            ).all()
            members_by_cluster: dict[int, list[ListingRecord]] = {}
            for cluster_id, member in rows:
                members_by_cluster.setdefault(cluster_id, []).append(member)
            for cluster_id, members in members_by_cluster.items():
                assessments = [
                    compare_listings(listing, record_to_listing(member))
                    for member in members
                ]
                if assessments and all(item.auto_cluster for item in assessments):
                    candidate_clusters.append(
                        (cluster_id, max(assessments, key=lambda item: item.score))
                    )

            if len(candidate_clusters) == 1:
                cluster_id, assessment = candidate_clusters[0]
                cluster = session.get(PropertyCluster, cluster_id)
                cluster.updated_at = datetime.now(UTC)
                self._add_member(session, cluster_id, record.id, assessment)
                return ClusterAssignment(cluster_id, True, assessment)

            # Legacy rows may predate the cluster tables. Permit one unambiguous
            # cross-source match to bootstrap a cluster during normal ingestion.
            member_ids = select(PropertyClusterMember.listing_id)
            unclustered = session.scalars(
                select(ListingRecord).where(
                    ListingRecord.id != record.id,
                    ListingRecord.id.not_in(member_ids),
                    *compatible_fields,
                )
            ).all()
            unclustered_matches = [
                (other, compare_listings(listing, record_to_listing(other)))
                for other in unclustered
            ]
            unclustered_matches = [
                pair for pair in unclustered_matches if pair[1].auto_cluster
            ]
            if not candidate_clusters and len(unclustered_matches) == 1:
                other, assessment = unclustered_matches[0]
                cluster = self._new_cluster(session)
                seed = DuplicateAssessment(
                    MatchType.EXACT, 100, ("cluster seed",), ()
                )
                self._add_member(session, cluster.id, other.id, seed)
                self._add_member(session, cluster.id, record.id, assessment)
                return ClusterAssignment(cluster.id, True, assessment)

            cluster = self._new_cluster(session)
            assessment = DuplicateAssessment(MatchType.EXACT, 100, ("cluster seed",), ())
            self._add_member(session, cluster.id, record.id, assessment)
            return ClusterAssignment(cluster.id, False, assessment)

    def rebuild(self, *, apply: bool = False) -> list[list[ListingSnapshot]]:
        """Compute complete-link clusters; persist only with explicit apply."""

        snapshots, memberships = self._load_snapshots_and_memberships()
        clusters = _compute_complete_link_clusters(snapshots)
        if apply:
            self.apply_reconciliation(build_reconciliation_plan(snapshots, memberships))
        return clusters

    def reconciliation_plan(self) -> ReconciliationPlan:
        snapshots, memberships = self._load_snapshots_and_memberships()
        return build_reconciliation_plan(snapshots, memberships)

    def audit_confirmed(self) -> list[ConfirmedClusterAudit]:
        snapshots, memberships = self._load_snapshots_and_memberships()
        return audit_confirmed_clusters(snapshots, memberships)

    def apply_reconciliation(self, plan: ReconciliationPlan | None = None) -> ReconciliationPlan:
        """Reconcile derived cluster rows atomically; source rows are untouched."""

        if plan is None:
            plan = self.reconciliation_plan()
        with self.session_factory.begin() as session:
            records = {
                record.id: record
                for record in session.scalars(select(ListingRecord)).all()
            }
            for cluster_id in plan.cluster_ids_to_delete:
                session.execute(
                    delete(PropertyClusterMember).where(
                        PropertyClusterMember.cluster_id == cluster_id
                    )
                )
                session.execute(
                    delete(PropertyCluster).where(PropertyCluster.id == cluster_id)
                )
            now = datetime.now(UTC)
            for cluster_id in plan.refreshed_cluster_ids:
                session.execute(
                    delete(PropertyClusterMember).where(
                        PropertyClusterMember.cluster_id == cluster_id
                    )
                )
                cluster = session.get(PropertyCluster, cluster_id)
                cluster.updated_at = now
                members = next(
                    group
                    for group in plan.computed_groups
                    if group == next(
                        existing_members
                        for existing_id, existing_members in plan.existing_groups
                        if existing_id == cluster_id
                    )
                )
                self._add_group_members(session, cluster.id, members, records)
            for members in plan.groups_to_create:
                cluster = PropertyCluster(created_at=now, updated_at=now)
                session.add(cluster)
                session.flush()
                self._add_group_members(session, cluster.id, members, records)
        return plan

    def _load_snapshots_and_memberships(self):
        with self.session_factory() as session:
            records = session.scalars(select(ListingRecord).order_by(ListingRecord.id)).all()
            memberships = dict(
                session.execute(
                    select(
                        PropertyClusterMember.listing_id,
                        PropertyClusterMember.cluster_id,
                    )
                ).all()
            )
        return (
            [
                ListingSnapshot(
                    record.id,
                    record_to_listing(record),
                    ensure_utc(record.last_seen_at),
                )
                for record in records
            ],
            memberships,
        )

    def _add_group_members(self, session, cluster_id, member_ids, records) -> None:
        representative = records[member_ids[0]]
        representative_listing = record_to_listing(representative)
        for listing_id in member_ids:
            record = records[listing_id]
            assessment = (
                DuplicateAssessment(MatchType.EXACT, 100, ("cluster seed",), ())
                if listing_id == representative.id
                else compare_listings(record_to_listing(record), representative_listing)
            )
            self._add_member(session, cluster_id, listing_id, assessment)

    @staticmethod
    def _add_member(
        session,
        cluster_id: int,
        listing_id: int,
        assessment: DuplicateAssessment,
    ) -> None:
        session.add(PropertyClusterMember(
            cluster_id=cluster_id,
            listing_id=listing_id,
            match_type=assessment.match_type.value,
            match_score=assessment.score,
            evidence_json=json.dumps(
                {
                    "positive": assessment.positive_evidence,
                    "conflicts": assessment.conflicts,
                },
                ensure_ascii=False,
            ),
            created_at=datetime.now(UTC),
        ))

    @staticmethod
    def _cluster_size(session, cluster_id: int) -> int:
        return len(session.scalars(select(PropertyClusterMember.id).where(
            PropertyClusterMember.cluster_id == cluster_id
        )).all())

    @staticmethod
    def _new_cluster(session) -> PropertyCluster:
        now = datetime.now(UTC)
        cluster = PropertyCluster(created_at=now, updated_at=now)
        session.add(cluster)
        session.flush()
        return cluster
