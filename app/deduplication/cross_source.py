"""Conservative, explainable cross-source property duplicate clustering."""

import json
import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum

from sqlalchemy import delete, select

from app.database.conversion import ensure_utc, record_to_listing
from app.database.models import ListingRecord, PropertyCluster, PropertyClusterMember
from app.models.property_listing import PropertyListing

AUTO_CLUSTER_MIN_SCORE = 70
AREA_TOLERANCE_M2 = 0.5
PRICE_RELATIVE_TOLERANCE = 0.02
_TITLE_NOISE = {
    "apartament", "dom", "mieszkanie", "na", "nowe", "oferta", "pokoj", "pokoje",
    "sprzedaz", "w", "z", "krakow",
}


class MatchType(StrEnum):
    EXACT = "EXACT"
    PROBABLE = "PROBABLE"
    POSSIBLE = "POSSIBLE"
    NO_MATCH = "NO_MATCH"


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


def normalize_text(value: str) -> str:
    value = unicodedata.normalize("NFKD", value.casefold())
    value = "".join(char for char in value if not unicodedata.combining(char))
    return re.sub(r"[^a-z0-9]+", " ", value).strip()


def compare_listings(a: PropertyListing, b: PropertyListing) -> DuplicateAssessment:
    """Compare two source records using tight structured tolerances."""

    conflicts: list[str] = []
    evidence: list[str] = []
    if a.source == b.source and a.source_listing_id != b.source_listing_id:
        conflicts.append("distinct identities from the same source")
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


def find_possible_duplicates(
    listings: list[ListingSnapshot],
    *,
    cluster_ids_by_listing_id: Mapping[int, int] | None = None,
    listing_id: int | None = None,
    min_score: int = 0,
) -> list[PossibleDuplicateCandidate]:
    """Return review-only POSSIBLE pairs from a coarse, deterministic prefilter."""

    cluster_ids_by_listing_id = cluster_ids_by_listing_id or {}
    candidates: list[PossibleDuplicateCandidate] = []
    ordered = sorted(listings, key=lambda item: item.database_id)
    for index, first in enumerate(ordered):
        for second in ordered[index + 1:]:
            if listing_id is not None and listing_id not in {
                first.database_id,
                second.database_id,
            }:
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


def _is_possible_prefilter_match(a: PropertyListing, b: PropertyListing) -> bool:
    """Avoid full comparison for records that cannot become useful review pairs."""

    if a.source == b.source:
        return False
    if a.property_type is not b.property_type:
        return False
    if normalize_text(a.city) != normalize_text(b.city):
        return False
    if a.rooms != b.rooms or abs(a.area_m2 - b.area_m2) > AREA_TOLERANCE_M2:
        return False
    price_delta = abs(a.price_pln - b.price_pln) / max(a.price_pln, b.price_pln)
    return price_delta <= 0.03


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
            cluster_ids = session.scalars(
                select(PropertyCluster.id).order_by(PropertyCluster.id)
            ).all()
            for cluster_id in cluster_ids:
                members = session.scalars(
                    select(ListingRecord)
                    .join(
                        PropertyClusterMember,
                        PropertyClusterMember.listing_id == ListingRecord.id,
                    )
                    .where(PropertyClusterMember.cluster_id == cluster_id)
                ).all()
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

        with self.session_factory() as session:
            records = session.scalars(select(ListingRecord).order_by(ListingRecord.id)).all()
            snapshots = [
                ListingSnapshot(r.id, record_to_listing(r), ensure_utc(r.last_seen_at))
                for r in records
            ]
        clusters: list[list[ListingSnapshot]] = []
        for item in snapshots:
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
        if apply:
            self._persist_rebuild(clusters)
        return clusters

    def _persist_rebuild(self, clusters: list[list[ListingSnapshot]]) -> None:
        with self.session_factory.begin() as session:
            session.execute(delete(PropertyClusterMember))
            session.execute(delete(PropertyCluster))
            now = datetime.now(UTC)
            for members in clusters:
                cluster = PropertyCluster(created_at=now, updated_at=now)
                session.add(cluster)
                session.flush()
                representative = members[0]
                for member in members:
                    assessment = (
                        DuplicateAssessment(MatchType.EXACT, 100, ("cluster seed",), ())
                        if member is representative
                        else compare_listings(member.listing, representative.listing)
                    )
                    self._add_member(session, cluster.id, member.database_id, assessment)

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
