"""Frozen pre-optimization assignment oracle from main 2a85b9b (test only)."""

from datetime import UTC, datetime

from sqlalchemy import select

from app.database.conversion import record_to_listing
from app.database.models import (
    ListingIdentityAlias,
    ListingRecord,
    PropertyCluster,
    PropertyClusterMember,
)
from app.deduplication.cross_source import (
    ClusterAssignment,
    ClusterService,
    DuplicateAssessment,
    MatchType,
    compare_listings,
)


class ReferenceClusterService(ClusterService):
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
