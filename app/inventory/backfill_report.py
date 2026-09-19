"""Read-only coverage report for known manually seeded and monitored inventory."""

from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import inspect, select

from app.database.conversion import ensure_utc, record_to_listing
from app.database.models import ListingRecord, PropertyClusterMember
from app.deduplication import ListingSnapshot, find_possible_duplicates
from app.models.property_listing import PropertyType
from app.recommendations.service import RecommendationService
from app.scoring import RecommendationClass


@dataclass(frozen=True, slots=True)
class BackfillCoverageReport:
    known: int
    recently_observed: int
    availability_unverified: int
    by_source: Counter[str]
    apartments: int
    houses: int
    missing_parking: int
    missing_year: int
    confirmed_groups: int
    possible_duplicates: int
    strong: int
    worth: int
    low: int


def calculate_backfill_coverage(repository, profile, settings) -> BackfillCoverageReport:
    """Calculate presentation-only market coverage from persisted local inventory."""

    by_source: Counter[str] = Counter()
    apartments = houses = missing_parking = missing_year = recent = 0
    snapshots: list[ListingSnapshot] = []
    cluster_members: Counter[int] = Counter()
    threshold = datetime.now(UTC) - timedelta(days=settings.max_age_days)
    with repository.session_factory() as session:
        records = session.scalars(select(ListingRecord)).all()
        for record in records:
            listing = record_to_listing(record)
            by_source[listing.source] += 1
            recent += int(ensure_utc(record.last_seen_at) >= threshold)
            apartments += int(listing.property_type is PropertyType.APARTMENT)
            houses += int(listing.property_type is PropertyType.HOUSE)
            missing_parking += int(listing.has_parking is None)
            missing_year += int(listing.construction_year is None)
            snapshots.append(ListingSnapshot(record.id, listing, ensure_utc(record.last_seen_at)))
        if "property_cluster_members" in inspect(session.get_bind()).get_table_names():
            for cluster_id in session.scalars(select(PropertyClusterMember.cluster_id)):
                cluster_members[cluster_id] += 1
    candidates = RecommendationService(repository, profile, settings).buyer_ranking_candidates(
        limit=10_000
    )
    classes = Counter(
        candidate.buyer_assessment.recommendation_class
        for candidate in candidates
        if candidate.buyer_assessment is not None
    )
    return BackfillCoverageReport(
        known=len(snapshots),
        recently_observed=recent,
        availability_unverified=len(snapshots) - recent,
        by_source=by_source,
        apartments=apartments,
        houses=houses,
        missing_parking=missing_parking,
        missing_year=missing_year,
        confirmed_groups=sum(size > 1 for size in cluster_members.values()),
        possible_duplicates=len(find_possible_duplicates(snapshots)),
        strong=classes[RecommendationClass.STRONG_CANDIDATE],
        worth=classes[RecommendationClass.WORTH_REVIEWING],
        low=classes[RecommendationClass.LOW_PRIORITY],
    )


def format_backfill_coverage(report: BackfillCoverageReport) -> str:
    lines = [
        "=== MANUAL INVENTORY COVERAGE ===",
        f"Known inventory: {report.known}",
        f"Recently observed: {report.recently_observed}",
        f"Availability unverified/older: {report.availability_unverified}",
    ]
    source_counts = ", ".join(
        f"{source}={count}" for source, count in sorted(report.by_source.items())
    )
    lines.append("By source: " + (source_counts or "none"))
    lines.extend(
        (
            f"Apartments: {report.apartments}",
            f"Houses: {report.houses}",
            f"STRONG_CANDIDATE: {report.strong}",
            f"WORTH_REVIEWING: {report.worth}",
            f"LOW_PRIORITY: {report.low}",
            f"Missing parking: {report.missing_parking}",
            f"Missing construction year: {report.missing_year}",
            f"Confirmed duplicate groups: {report.confirmed_groups}",
            f"Possible duplicate pairs: {report.possible_duplicates}",
            "Availability is only as recent as the latest local observation; "
            "older inventory is unverified.",
        )
    )
    return "\n".join(lines)


def main() -> int:
    """Expose the read-only ``python -m app.inventory.backfill_report`` command."""

    from app.inventory.backfill_report_cli import main as cli_main

    return cli_main()


if __name__ == "__main__":
    raise SystemExit(main())
