"""Read-only known-inventory price-per-square-metre analytics."""

import argparse
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from pydantic import ValidationError
from sqlalchemy import inspect, select
from sqlalchemy.orm import sessionmaker

from app.analytics import (
    BenchmarkEngine,
    BenchmarkScope,
    BenchmarkSettings,
    BenchmarkStats,
    InventoryObservation,
    ListingMarketContextService,
)
from app.analytics.market_benchmark import SnapshotBenchmarkEngine
from app.database import ListingRepository, create_database_engine
from app.database.conversion import ensure_utc, record_to_listing
from app.database.models import ListingRecord, PropertyClusterMember
from app.deduplication import (
    ListingSnapshot,
    group_possible_duplicates,
    select_representative,
)
from app.models.property_listing import PropertyType


def load_observations(
    repository: ListingRepository, *, skip_invalid: bool = False
) -> list[InventoryObservation]:
    """Detach all inventory rows using SELECT-only repository infrastructure."""

    with repository.session_factory() as session:
        records = session.scalars(
            select(ListingRecord).order_by(ListingRecord.id)
        ).all()
        if skip_invalid:
            valid_records = []
            for record in records:
                try:
                    record_to_listing(record)
                except (ValidationError, ValueError, TypeError):
                    continue
                valid_records.append(record)
            records = valid_records
        memberships = (
            session.execute(
                select(
                    PropertyClusterMember.cluster_id,
                    PropertyClusterMember.listing_id,
                )
            ).all()
            if inspect(session.get_bind()).has_table("property_cluster_members")
            else []
        )
        records_by_id = {record.id: record for record in records}
        clustered_ids = {listing_id for _, listing_id in memberships}
        selected_ids = {record.id for record in records if record.id not in clustered_ids}
        clusters: dict[int, list[ListingRecord]] = {}
        for cluster_id, listing_id in memberships:
            if listing_id in records_by_id:
                clusters.setdefault(cluster_id, []).append(records_by_id[listing_id])
        for members in clusters.values():
            representative = select_representative(
                [
                    ListingSnapshot(
                        record.id,
                        record_to_listing(record),
                        ensure_utc(record.last_seen_at),
                    )
                    for record in members
                ]
            )
            selected_ids.add(representative.database_id)
        return [
            InventoryObservation(
                database_id=record.id,
                listing=record_to_listing(record),
                last_seen_at=ensure_utc(record.last_seen_at),
            )
            for record in records
            if record.id in selected_ids
        ]


def possible_duplicate_adjusted_observations(
    observations: list[InventoryObservation],
) -> list[InventoryObservation]:
    """Select one representative per transient complete-link POSSIBLE group."""

    snapshots = [
        ListingSnapshot(
            observation.database_id,
            observation.listing,
            observation.last_seen_at,
        )
        for observation in observations
    ]
    selected_ids = {
        select_representative(group).database_id
        for group in group_possible_duplicates(snapshots)
    }
    return [
        observation
        for observation in observations
        if observation.database_id in selected_ids
    ]


def build_market_context_service(
    repository: ListingRepository,
    settings: BenchmarkSettings | None = None,
    *,
    now: datetime | None = None,
    skip_invalid: bool = False,
) -> ListingMarketContextService:
    """Build reusable raw and sensitivity engines from one inventory load."""

    reference = now or datetime.now(UTC)
    raw_observations = load_observations(repository, skip_invalid=skip_invalid)
    settings = settings or BenchmarkSettings.from_environment()
    raw_engine = SnapshotBenchmarkEngine(raw_observations, settings, now=reference)
    adjusted_engine = SnapshotBenchmarkEngine(
        possible_duplicate_adjusted_observations(raw_engine.observations),
        settings,
        now=reference,
    )
    return ListingMarketContextService(raw_engine, adjusted_engine)


def overview_segments(
    engine: BenchmarkEngine, property_type: PropertyType
) -> list[BenchmarkStats]:
    """Return overall, city, and sufficiently populated specific segments."""

    segments = []
    overall = engine.statistics(
        property_type, BenchmarkScope.OVERALL, "All recent known inventory"
    )
    if overall:
        segments.append(overall)
    city = engine.statistics(property_type, BenchmarkScope.CITY, engine.city)
    if city:
        segments.append(city)
    districts = sorted(
        {
            observation.listing.district
            for observation in engine.observations
            if observation.listing.property_type is property_type
            and observation.listing.city.casefold() == engine.city.casefold()
            and observation.listing.district
        },
        key=str.casefold,
    )
    for district_name in districts:
        district = engine.statistics(
            property_type, BenchmarkScope.DISTRICT, district_name
        )
        if district and district.count >= engine.settings.min_district_sample:
            segments.append(district)
    localities = sorted(
        {
            observation.listing.city
            for observation in engine.observations
            if observation.listing.property_type is property_type
            and observation.listing.city.casefold() != engine.city.casefold()
        },
        key=str.casefold,
    )
    for locality_name in localities:
        locality = engine.statistics(
            property_type, BenchmarkScope.LOCALITY, locality_name
        )
        if locality and locality.count >= engine.settings.min_district_sample:
            segments.append(locality)
    return segments


def format_overview(engine: BenchmarkEngine, property_types: list[PropertyType]) -> str:
    lines = []
    for property_type in property_types:
        lines.extend(
            [
                f"=== {property_type.value.upper()}S ===",
                "Scope | N | Median PLN/m² | Mean | Min | Max | Q1 | Q3 | Outliers",
            ]
        )
        segments = overview_segments(engine, property_type)
        for benchmark in segments:
            lines.append(_format_benchmark_row(benchmark))
        if not segments:
            lines.append("No valid recent known-inventory observations.")
        lines.append("")
    return "\n".join(lines).rstrip()


def format_relative_listings(engine: BenchmarkEngine, metrics, *, limit: int) -> str:
    lines = [
        "=== RELATIVE LISTINGS ===",
        "Rank | Type | Location | Price | Area | PLN/m² | Benchmark | Δ% | "
        "Evidence | Title",
    ]
    for rank, metric in enumerate(metrics[:limit], 1):
        listing = metric.observation.listing
        location = ", ".join(
            part for part in (listing.district, listing.city) if part
        )
        benchmark = (
            f"{metric.benchmark.scope.value}:{metric.benchmark.scope_name} "
            f"(n={metric.benchmark.count})"
        )
        lines.append(
            f"{rank} | {listing.property_type.value} | {location} | "
            f"{listing.price_pln:,} PLN | {listing.area_m2:g} m² | "
            f"{metric.listing_price_per_m2:,.0f} | {benchmark} | "
            f"{metric.difference_percent:+.1f}% | {metric.evidence.value} | "
            f"{listing.title}"
        )
    if not metrics:
        lines.append("No listings have a usable known-inventory benchmark.")
    return "\n".join(lines)


def format_listing_inspection(engine: BenchmarkEngine, observation) -> str:
    metric = engine.relative_metric(observation)
    listing = observation.listing
    location = ", ".join(part for part in (listing.district, listing.city) if part)
    lines = [
        f"Database ID: {observation.database_id}",
        f"Source listing ID: {listing.source_listing_id}",
        f"Title: {listing.title}",
        f"Location: {location}",
        f"Type: {listing.property_type.value}",
        f"Price: {listing.price_pln:,} PLN",
        f"Area: {listing.area_m2:g} m²",
        f"Listing PLN/m²: {listing.price_per_m2_pln:,.2f}",
    ]
    if metric is None:
        lines.append("Benchmark: unavailable from recent known inventory")
        return "\n".join(lines)
    benchmark = metric.benchmark
    lines.extend(
        [
            f"Benchmark scope: {benchmark.scope.value} — {benchmark.scope_name}",
            f"Sample size: {benchmark.count}",
            f"Median PLN/m²: {benchmark.median:,.2f}",
            f"Q1 / Q3: {benchmark.q1:,.2f} / {benchmark.q3:,.2f}",
            f"Difference PLN/m²: {metric.difference_pln_per_m2:+,.2f}",
            f"Difference %: {metric.difference_percent:+.2f}%",
            f"Relative label: {metric.label.value}",
            f"Evidence quality: {metric.evidence.value}",
        ]
    )
    return "\n".join(lines)


def _format_benchmark_row(benchmark: BenchmarkStats) -> str:
    scope = f"{benchmark.scope.value}:{benchmark.scope_name}"
    return (
        f"{scope} | {benchmark.count} | {benchmark.median:,.0f} | "
        f"{benchmark.mean:,.0f} | {benchmark.minimum:,.0f} | "
        f"{benchmark.maximum:,.0f} | {benchmark.q1:,.0f} | "
        f"{benchmark.q3:,.0f} | {benchmark.potential_outliers}"
    )


def format_duplicate_sensitivity(
    raw: BenchmarkEngine,
    adjusted: BenchmarkEngine,
    property_types: list[PropertyType],
) -> str:
    """Compare primary raw statistics with a non-authoritative sensitivity view."""

    lines = [
        "=== POSSIBLE-DUPLICATE-ADJUSTED SENSITIVITY ===",
        "Analytical only; POSSIBLE relationships are not confirmed identity.",
        "Type | Scope | Raw N | Adjusted N | Suppressed | Raw median | "
        "Adjusted median | Median delta | Raw mean | Adjusted mean",
    ]
    for property_type in property_types:
        raw_segments = {
            (item.scope, item.scope_name): item
            for item in overview_segments(raw, property_type)
        }
        adjusted_segments = {
            (item.scope, item.scope_name): item
            for item in overview_segments(adjusted, property_type)
        }
        for key in sorted(
            raw_segments,
            key=lambda item: (item[0].value, item[1].casefold()),
        ):
            raw_stats = raw_segments[key]
            adjusted_stats = adjusted_segments.get(key)
            adjusted_count = adjusted_stats.count if adjusted_stats else 0
            adjusted_median = adjusted_stats.median if adjusted_stats else 0
            adjusted_mean = adjusted_stats.mean if adjusted_stats else 0
            lines.append(
                f"{property_type.value} | {key[0].value}:{key[1]} | "
                f"{raw_stats.count} | {adjusted_count} | "
                f"{raw_stats.count - adjusted_count} | {raw_stats.median:,.0f} | "
                f"{adjusted_median:,.0f} | "
                f"{adjusted_median - raw_stats.median:+,.0f} | "
                f"{raw_stats.mean:,.0f} | {adjusted_mean:,.0f}"
            )
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--property-type", choices=("apartment", "house"))
    parser.add_argument("--district")
    parser.add_argument("--limit", type=int, default=20)
    parser.add_argument("--max-age-days", type=int)
    parser.add_argument("--duplicate-sensitivity", action="store_true")
    inspection = parser.add_mutually_exclusive_group()
    inspection.add_argument("--listing-id", type=int)
    inspection.add_argument("--source-listing-id")
    arguments = parser.parse_args(argv)
    if arguments.limit <= 0:
        parser.error("--limit must be positive")
    if arguments.max_age_days is not None and arguments.max_age_days <= 0:
        parser.error("--max-age-days must be positive")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    path = Path("data/property_radar.db").resolve()
    if not path.is_file():
        parser.error(f"Database not found: {path}")
    settings = BenchmarkSettings.from_environment()
    if arguments.max_age_days is not None:
        settings = BenchmarkSettings(
            min_district_sample=settings.min_district_sample,
            min_city_sample=settings.min_city_sample,
            max_age_days=arguments.max_age_days,
        )
    engine = create_database_engine(f"sqlite:///file:{path.as_posix()}?mode=ro&uri=true")
    try:
        repository = ListingRepository(sessionmaker(engine, expire_on_commit=False))
        observations = load_observations(repository)
        benchmark_engine = BenchmarkEngine(
            observations, settings, now=datetime.now(UTC)
        )
        if arguments.listing_id is not None or arguments.source_listing_id:
            observation = next(
                (
                    item
                    for item in observations
                    if (
                        arguments.listing_id is not None
                        and item.database_id == arguments.listing_id
                    )
                    or (
                        arguments.source_listing_id
                        and item.listing.source_listing_id
                        == arguments.source_listing_id
                    )
                ),
                None,
            )
            if observation is None:
                parser.error("Stored listing was not found")
            print(format_listing_inspection(benchmark_engine, observation))
            return 0

        property_types = (
            [PropertyType(arguments.property_type)]
            if arguments.property_type
            else list(PropertyType)
        )
        print(format_overview(benchmark_engine, property_types))
        if arguments.duplicate_sensitivity:
            adjusted_observations = possible_duplicate_adjusted_observations(
                benchmark_engine.observations
            )
            adjusted_engine = BenchmarkEngine(
                adjusted_observations,
                settings,
                now=datetime.now(UTC),
            )
            print()
            print(
                format_duplicate_sensitivity(
                    benchmark_engine, adjusted_engine, property_types
                )
            )
        metrics = benchmark_engine.relative_metrics(
            property_types[0] if len(property_types) == 1 else None
        )
        if arguments.district:
            metrics = [
                metric
                for metric in metrics
                if metric.observation.listing.district
                and metric.observation.listing.district.casefold()
                == arguments.district.casefold()
            ]
        print()
        print(format_relative_listings(benchmark_engine, metrics, limit=arguments.limit))
        return 0
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
