"""Audit or explicitly rebuild conservative cross-source duplicate clusters."""

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from sqlalchemy import inspect, select
from sqlalchemy.orm import sessionmaker

from app.database import ListingRepository, create_database_engine, initialize_database
from app.database.conversion import ensure_utc, record_to_listing
from app.database.models import ListingRecord, PropertyClusterMember
from app.deduplication import (
    ClusterService,
    ConfirmedClusterState,
    ListingSnapshot,
    compare_listings,
    find_possible_duplicates,
    select_representative,
)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rebuild", action="store_true")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--listing-id", type=int)
    parser.add_argument("--cluster-id", type=int)
    parser.add_argument("--possible", action="store_true")
    parser.add_argument("--audit-confirmed", action="store_true")
    parser.add_argument("--limit", type=int, default=20)
    parser.add_argument("--min-score", type=int, default=0)
    parser.add_argument("--json", action="store_true")
    arguments = parser.parse_args(argv)
    if arguments.apply and not arguments.rebuild:
        parser.error("--apply requires --rebuild")
    if arguments.apply and arguments.possible:
        parser.error("--possible is read-only and cannot be combined with --apply")
    if arguments.json and not (arguments.possible or arguments.audit_confirmed):
        parser.error("--json is available with --possible or --audit-confirmed")
    if arguments.limit <= 0:
        parser.error("--limit must be positive")
    if arguments.min_score < 0:
        parser.error("--min-score must be zero or greater")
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
        if arguments.audit_confirmed:
            audits = service.audit_confirmed()
            _print_confirmed_audit(audits, as_json=arguments.json)
            return 0
        if arguments.possible:
            candidates = find_possible_candidates(
                repository,
                listing_id=arguments.listing_id,
                min_score=arguments.min_score,
            )
            _print_possible_candidates(
                candidates[:arguments.limit],
                as_json=arguments.json,
                total=len(candidates),
            )
            return 0
        if arguments.rebuild:
            plan = service.reconciliation_plan()
            clusters = service.rebuild(apply=arguments.apply)
            print(f"Mode: {'APPLY' if arguments.apply else 'DRY RUN'}")
            _print_computed_clusters(clusters)
            _print_reconciliation_plan(plan)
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


def find_possible_candidates(
    repository,
    *,
    listing_id: int | None,
    min_score: int,
    listing_ids: set[int] | None = None,
):
    """Load detached rows and compute review candidates without database mutation."""

    with repository.session_factory() as session:
        records = session.scalars(select(ListingRecord).order_by(ListingRecord.id)).all()
        memberships = (
            session.execute(
                select(
                    PropertyClusterMember.listing_id,
                    PropertyClusterMember.cluster_id,
                )
            ).all()
            if inspect(session.get_bind()).has_table("property_cluster_members")
            else []
        )
    snapshots = [
        ListingSnapshot(
            record.id,
            record_to_listing(record),
            ensure_utc(record.last_seen_at),
        )
        for record in records
    ]
    cluster_ids_by_listing_id = dict(memberships)
    return find_possible_duplicates(
        snapshots,
        cluster_ids_by_listing_id=cluster_ids_by_listing_id,
        listing_id=listing_id,
        listing_ids=listing_ids,
        min_score=min_score,
    )


def _print_possible_candidates(candidates, *, as_json: bool, total: int) -> None:
    payload = {
        "candidate_count": total,
        "candidates": [_possible_candidate_payload(candidate) for candidate in candidates],
    }
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return
    print(f"Possible duplicate review candidates: {total}")
    for index, candidate in enumerate(candidates, 1):
        assessment = candidate.assessment
        print(f"\nReview priority {index}: similarity score {assessment.score}")
        _print_possible_listing("Listing A", candidate.listing_a, candidate.listing_a_cluster_id)
        _print_possible_listing("Listing B", candidate.listing_b, candidate.listing_b_cluster_id)
        print(f"Match type: {assessment.match_type.value}")
        print(f"Positive evidence: {', '.join(assessment.positive_evidence) or 'none'}")
        print(f"Conflicting evidence: {', '.join(assessment.conflicts) or 'none'}")
        if (
            candidate.listing_a_cluster_id is not None
            and candidate.listing_b_cluster_id is not None
            and candidate.listing_a_cluster_id != candidate.listing_b_cluster_id
        ):
            print("Confirmed clusters: different")


def _print_possible_listing(label, snapshot, cluster_id: int | None) -> None:
    data = _listing_payload(snapshot, cluster_id)
    print(
        f"{label}: DB {data['database_id']} | {data['source']}/"
        f"{data['source_listing_id']} | {data['title']}"
    )
    print(
        "  "
        + " | ".join(
            f"{name}={data[name]}"
            for name in (
                "city",
                "district",
                "street",
                "property_type",
                "price_pln",
                "area_m2",
                "rooms",
                "floor",
                "construction_year",
                "has_parking",
                "has_garden",
                "is_confirmed_cluster_member",
                "confirmed_cluster_id",
            )
        )
    )


def _possible_candidate_payload(candidate) -> dict:
    return {
        "pair": {
            "listing_a_id": candidate.listing_a.database_id,
            "listing_b_id": candidate.listing_b.database_id,
        },
        "assessment": {
            "match_type": candidate.assessment.match_type.value,
            "score": candidate.assessment.score,
            "positive_evidence": list(candidate.assessment.positive_evidence),
            "conflicting_evidence": list(candidate.assessment.conflicts),
        },
        "listing_a": _listing_payload(
            candidate.listing_a, candidate.listing_a_cluster_id
        ),
        "listing_b": _listing_payload(
            candidate.listing_b, candidate.listing_b_cluster_id
        ),
    }


def _listing_payload(snapshot, cluster_id: int | None) -> dict:
    listing = snapshot.listing
    return {
        "database_id": snapshot.database_id,
        "source": listing.source,
        "source_listing_id": listing.source_listing_id,
        "title": listing.title,
        "city": listing.city,
        "district": listing.district,
        "street": listing.street,
        "property_type": listing.property_type.value,
        "price_pln": listing.price_pln,
        "area_m2": listing.area_m2,
        "rooms": listing.rooms,
        "floor": listing.floor,
        "construction_year": listing.construction_year,
        "has_parking": listing.has_parking,
        "has_garden": listing.has_garden,
        "url": str(listing.url),
        "is_confirmed_cluster_member": cluster_id is not None,
        "confirmed_cluster_id": cluster_id,
    }


def _print_confirmed_audit(audits, *, as_json: bool) -> None:
    payload = {
        "confirmed_cluster_count": len(audits),
        "valid_cluster_count": sum(
            audit.state is ConfirmedClusterState.VALID for audit in audits
        ),
        "stale_cluster_count": sum(
            audit.state is ConfirmedClusterState.STALE for audit in audits
        ),
        "clusters": [
            {
                "cluster_id": audit.cluster_id,
                "state": audit.state.value,
                "members": [_listing_payload(member, audit.cluster_id) for member in audit.members],
                "pairwise_assessments": [
                    {
                        "listing_a_id": first,
                        "listing_b_id": second,
                        "match_type": assessment.match_type.value,
                        "score": assessment.score,
                        "positive_evidence": list(assessment.positive_evidence),
                        "conflicting_evidence": list(assessment.conflicts),
                        "auto_cluster_eligible": assessment.auto_cluster,
                    }
                    for first, second, assessment in audit.pairwise_assessments
                ],
            }
            for audit in audits
        ],
    }
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return
    print(f"Confirmed multi-member clusters: {payload['confirmed_cluster_count']}")
    print(f"Valid: {payload['valid_cluster_count']}")
    print(f"Stale: {payload['stale_cluster_count']}")
    for audit in audits:
        print(f"\nCluster {audit.cluster_id}: {audit.state.value}")
        for member in audit.members:
            _print_possible_listing("Member", member, audit.cluster_id)
        for first, second, assessment in audit.pairwise_assessments:
            print(
                f"  {first} vs {second}: {assessment.match_type.value} "
                f"score={assessment.score} auto={assessment.auto_cluster} "
                f"evidence={list(assessment.positive_evidence)} "
                f"conflicts={list(assessment.conflicts)}"
            )


def _print_reconciliation_plan(plan) -> None:
    print("Reconciliation plan:")
    print(f"Existing confirmed clusters: {len(plan.existing_groups)}")
    print(f"Existing confirmed memberships: {sum(len(group) for _, group in plan.existing_groups)}")
    print(f"Computed clusters: {len(plan.computed_groups)}")
    print(f"Unchanged clusters: {len(plan.unchanged_cluster_ids)}")
    print(f"Clusters to delete: {len(plan.cluster_ids_to_delete)}")
    print(f"Clusters to create: {len(plan.groups_to_create)}")
    print(f"Memberships to remove: {plan.membership_removals}")
    print(f"Memberships to add: {plan.membership_additions}")
    refresh_count = sum(
        len(group)
        for cluster_id, group in plan.existing_groups
        if cluster_id in plan.refreshed_cluster_ids
    )
    print(f"Memberships to refresh: {refresh_count}")


if __name__ == "__main__":
    raise SystemExit(main())
