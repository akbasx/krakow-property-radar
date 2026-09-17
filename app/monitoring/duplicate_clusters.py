"""Audit or explicitly rebuild conservative cross-source duplicate clusters."""

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from sqlalchemy import inspect, select
from sqlalchemy.orm import sessionmaker

from app.database import ListingRepository, create_database_engine, initialize_database
from app.database.conversion import record_to_listing
from app.database.models import ListingRecord, PropertyClusterMember
from app.deduplication import ClusterService, compare_listings, select_representative


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rebuild", action="store_true")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--listing-id", type=int)
    parser.add_argument("--cluster-id", type=int)
    arguments = parser.parse_args(argv)
    if arguments.apply and not arguments.rebuild:
        parser.error("--apply requires --rebuild")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    path = Path("data/property_radar.db").resolve()
    if not path.is_file():
        parser.error(f"Database not found: {path}")
    url = (
        "sqlite:///" + path.as_posix()
        if arguments.apply
        else f"sqlite:///file:{path.as_posix()}?mode=ro&uri=true"
    )
    engine = create_database_engine(url)
    try:
        if arguments.apply:
            initialize_database(engine)
        repository = ListingRepository(sessionmaker(engine, expire_on_commit=False))
        service = ClusterService(repository.session_factory)
        if arguments.rebuild:
            clusters = service.rebuild(apply=arguments.apply)
            print(f"Mode: {'APPLY' if arguments.apply else 'DRY RUN'}")
            _print_computed_clusters(clusters)
            return 0
        if "property_cluster_members" not in inspect(engine).get_table_names():
            print("No persisted cluster schema. Use --rebuild for a read-only preview.")
            return 0
        if arguments.listing_id is not None:
            _inspect_listing(repository, arguments.listing_id)
        else:
            _print_persisted_clusters(repository, arguments.cluster_id)
        return 0
    finally:
        engine.dispose()


def _print_computed_clusters(clusters) -> None:
    multi = [cluster for cluster in clusters if len(cluster) > 1]
    print(f"Listings: {sum(map(len, clusters))}")
    print(f"Clusters: {len(clusters)}")
    print(f"Cross-source clusters: {len(multi)}")
    for index, cluster in enumerate(multi, 1):
        representative = select_representative(cluster)
        print(f"\nCluster preview {index}; representative listing {representative.database_id}")
        for item in cluster:
            identity = f"{item.listing.source}/{item.listing.source_listing_id}"
            print(f"  {item.database_id}: {identity} — {item.listing.title}")


def _print_persisted_clusters(repository, cluster_id: int | None) -> None:
    with repository.session_factory() as session:
        statement = (
            select(PropertyClusterMember, ListingRecord)
            .join(ListingRecord, ListingRecord.id == PropertyClusterMember.listing_id)
            .order_by(PropertyClusterMember.cluster_id, ListingRecord.id)
        )
        if cluster_id is not None:
            statement = statement.where(PropertyClusterMember.cluster_id == cluster_id)
        rows = session.execute(statement).all()
    groups = {}
    for membership, record in rows:
        groups.setdefault(membership.cluster_id, []).append((membership, record))
    for identity, members in groups.items():
        if cluster_id is None and len(members) < 2:
            continue
        print(f"Cluster {identity} ({len(members)} members)")
        for membership, record in members:
            source_identity = f"{record.source}/{record.source_listing_id}"
            match = f"{membership.match_type} {membership.match_score}"
            print(f"  {record.id}: {source_identity} — {match}")


def _inspect_listing(repository, listing_id: int) -> None:
    with repository.session_factory() as session:
        target = session.get(ListingRecord, listing_id)
        records = session.scalars(select(ListingRecord).where(ListingRecord.id != listing_id)).all()
    if target is None:
        raise SystemExit(f"Listing {listing_id} was not found.")
    listing = record_to_listing(target)
    print(f"Listing {listing_id}: {listing.source}/{listing.source_listing_id}")
    for record in records:
        assessment = compare_listings(listing, record_to_listing(record))
        if assessment.match_type.value == "NO_MATCH":
            continue
        evidence = json.dumps(assessment.positive_evidence, ensure_ascii=False)
        print(
            f"  {record.id}: {assessment.match_type} "
            f"score={assessment.score} {evidence}"
        )


if __name__ == "__main__":
    raise SystemExit(main())
