"""Offline buyer-ranking benchmark; see docs/buyer-ranking-performance.md."""

import argparse
import cProfile
import hashlib
import json
import pstats
import statistics
import sys
from collections import Counter
from contextlib import ExitStack, contextmanager
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from unittest.mock import patch

from sqlalchemy import event
from sqlalchemy.orm import sessionmaker

from app.analytics import BenchmarkSettings
from app.config_loader import load_search_profile
from app.database import ListingRepository, create_database_engine, initialize_database
from app.database.conversion import listing_to_record
from app.database.models import ManualListingEnrichment, PropertyCluster, PropertyClusterMember
from app.filters import HardFilterEngine
from app.inventory.models import InventorySeed
from app.inventory.service import InventoryService
from app.models.property_listing import PropertyCondition, PropertyListing
from app.recommendations.service import RecommendationSettings
from benchmarks.ranking_reference import (
    BASE_REF,
    historical_module,
    measured_modules,
    ranking_implementation,
)

NOW = datetime(2026, 10, 5, 12, tzinfo=UTC)
ROOT = Path(__file__).resolve().parents[1]


def generated_listing(index):
    """Mixed inventory; paired units exercise cross-source possible review."""
    unit = index // 2
    city = ("Kraków", "Skawina", "Wieliczka", "KRAKÓW")[unit % 4]
    return PropertyListing(
        source=("otodom", "morizon", "gratka", "domiporta", "olx")[index % 5],
        source_listing_id=f"synthetic-{index}",
        url=f"https://example.invalid/{index}",
        title=f"Jasny przestronny rodzinny {unit % 19}",
        transaction_type="sale",
        property_type="house" if unit % 5 == 0 else "apartment",
        market_type="secondary",
        price_pln=550_000 + (unit % 39) * 10_000,
        area_m2=55.0 + (unit % 110) * 0.7,
        rooms=2 + unit % 4,
        city=city,
        district=("Dębniki", "Ruczaj", "Podgórze", None)[unit % 4],
        # Unknown independent identity signals make cross-source review possible.
        street=None,
        floor=None,
        construction_year=None if unit % 3 else 2010 + unit % 14,
        has_parking=(True, None, False)[unit % 7 % 3],
        has_garden=unit % 5 == 0,
        has_balcony=unit % 2 == 0,
        condition=([None] + list(PropertyCondition))[unit % 7],
        description=f"{city}, okolice centrum\nJasne pokoje i oddzielna kuchnia.",
        fetched_at=NOW,
    )


@contextmanager
def synthetic_repository(size, *, clusters=True):
    with TemporaryDirectory(prefix="buyer-ranking-") as directory:
        engine = create_database_engine(f"sqlite:///{Path(directory, 'inventory.db').as_posix()}")
        initialize_database(engine)
        repository = ListingRepository(sessionmaker(engine, expire_on_commit=False))
        with repository.session_factory.begin() as session:
            for index in range(size):
                record = listing_to_record(
                    generated_listing(index),
                    first_seen_at=NOW - timedelta(days=20),
                    last_seen_at=NOW - timedelta(days=40 if index % 37 == 36 else index % 4),
                )
                record.inventory_origin = "SEEDED" if index % 2 else "MONITORED"
                session.add(record)
            session.flush()
            if clusters:
                # Known cross-source pairs and legacy unclustered rows.
                for index in range(0, size - 1, 10):
                    cluster = PropertyCluster(created_at=NOW, updated_at=NOW)
                    session.add(cluster)
                    session.flush()
                    for listing_id in (index + 1, index + 2):
                        session.add(
                            PropertyClusterMember(
                                listing_id=listing_id,
                                cluster_id=cluster.id,
                                match_type="PROBABLE",
                                match_score=80,
                                evidence_json='["synthetic"]',
                                created_at=NOW,
                            )
                        )
            for listing_id in range(1, size + 1, 23):
                session.add(
                    ManualListingEnrichment(
                        listing_id=listing_id,
                        parking_status="confirmed",
                        construction_year=2020,
                        condition="modern",
                        verified_at=NOW,
                        updated_at=NOW,
                    )
                )
        try:
            yield repository, engine
        finally:
            engine.dispose()


def canonical_candidates(candidates):
    return [
        {**asdict(candidate), "listing": candidate.listing.model_dump(mode="json")}
        for candidate in candidates
    ]


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def run_once(size, *, reference_ref=None, mode="ranking", batch=20, profile_path=None):
    profile = load_search_profile(ROOT / "config/search_profile.yaml")
    with synthetic_repository(size) as (repository, engine), ExitStack() as stack:
        service_class = stack.enter_context(ranking_implementation(reference_ref))
        stack.enter_context(
            patch(
                "app.analytics.BenchmarkSettings.from_environment", return_value=BenchmarkSettings()
            )
        )
        stack.enter_context(
            patch.object(
                RecommendationSettings, "from_environment", return_value=RecommendationSettings()
            )
        )
        calls = Counter()
        phases = Counter()
        statements = Counter()
        exact_queries = Counter()

        def query(_connection, _cursor, statement, _parameters, _context, _many):
            statements[statement] += 1
            exact_queries[(statement, repr(_parameters))] += 1

        event.listen(engine, "before_cursor_execute", query)

        def counted(module, name):
            original = getattr(module, name)

            def wrapper(*args, **kwargs):
                calls[name] += 1
                return original(*args, **kwargs)

            stack.enter_context(patch.object(module, name, wrapper))

        for module, name in zip(
            measured_modules(reference_ref), ("normalize_text", "calculate_statistics"), strict=True
        ):
            counted(module, name)
        if reference_ref and mode == "import":
            # Confirmed assignment is intentionally current/unchanged in both
            # modes. Count its normalization as well as the historical review
            # namespace, giving both import measurements identical coverage.
            from app.deduplication import cross_source

            counted(cross_source, "normalize_text")

        def timed(owner, name, label):
            original = getattr(owner, name)

            def wrapper(*args, **kwargs):
                start = perf_counter()
                try:
                    calls[label] += 1
                    return original(*args, **kwargs)
                finally:
                    phases[label] += perf_counter() - start

            stack.enter_context(patch.object(owner, name, wrapper))

        timed(HardFilterEngine, "evaluate", "hard_filter")
        from app.scoring import BuyerAssessmentService, OpportunityScorer

        timed(OpportunityScorer, "score", "opportunity_scoring")
        timed(BuyerAssessmentService, "assess", "buyer_scoring")
        timed(service_class, "_ranking_key", "sorting_keys")
        timed(service_class, "buyer_ranking_candidates", "ranking_total")
        from app.monitoring import market_benchmark

        timed(market_benchmark, "build_market_context_service", "market_setup")
        if reference_ref:
            market_module = historical_module("app/monitoring/market_benchmark.py", reference_ref)
            context_module = historical_module(
                "app/analytics/listing_market_context.py", reference_ref
            )
        else:
            from app.analytics import listing_market_context as context_module

            market_module = market_benchmark
        timed(market_module, "load_observations", "market_candidate_loading")
        timed(market_module, "group_possible_duplicates", "market_duplicate_review")
        grouping = (
            "group_possible_duplicates" if reference_ref else "group_recommendation_duplicates"
        )
        timed(sys.modules[service_class.__module__], grouping, "ranking_review")
        timed(context_module.ListingMarketContextService, "evaluate", "market_evaluation")
        profiler = cProfile.Profile() if profile_path else None
        if profiler:
            profiler.enable()
        start = perf_counter()
        if mode == "import":
            # Real inserts and updates; the original cluster assignment remains
            # identical in both modes so the end-to-end delta comes from ranking.
            seeds = [InventorySeed(generated_listing(i), NOW) for i in range(min(batch, size))]
            seeds += [
                InventorySeed(
                    generated_listing(size + i).model_copy(
                        update={
                            "price_pln": 700_000,
                            "area_m2": 85.0,
                            "has_parking": True,
                        }
                    ),
                    NOW,
                )
                for i in range(max(1, batch // 4))
            ]
            seeds += [
                InventorySeed(
                    generated_listing(size + batch + i).model_copy(update={"price_pln": 1_200_000}),
                    NOW,
                )
                for i in range(batch // 4)
            ]

            class FixedDatetime(datetime):
                @classmethod
                def now(cls, tz=None):
                    return NOW if tz else NOW.replace(tzinfo=None)

            with (
                patch("app.inventory.service.datetime", FixedDatetime),
                patch(f"{service_class.__module__}.datetime", FixedDatetime),
            ):
                importer = InventoryService(repository, HardFilterEngine(profile))
                summary = importer.import_seeds(seeds)
                result = asdict(summary)
                # dataclasses.asdict reconstructs Counter from (key, value)
                # pairs, turning those pairs into keys. Preserve actual counts.
                result["filter_counts"] = dict(summary.filter_counts)
        else:
            service = service_class(repository, profile)
            result = canonical_candidates(service.buyer_ranking_candidates(now=NOW, limit=size + 1))
        elapsed = perf_counter() - start
        if profiler:
            profiler.disable()
            profiler.dump_stats(str(profile_path))
            pstats.Stats(profiler).sort_stats("cumulative").print_stats(30)
        event.remove(engine, "before_cursor_execute", query)
        return {
            "size": size,
            "mode": mode,
            "seconds": elapsed,
            "sql": sum(statements.values()),
            "repeated_sql_templates": sum(max(0, count - 1) for count in statements.values()),
            "repeated_queries": sum(max(0, count - 1) for count in exact_queries.values()),
            "calls": dict(calls),
            "phases_seconds": dict(phases),
            "result_count": len(result),
            "result_sha256": digest(result),
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sizes", type=int, nargs="+", default=[500, 1000, 4300])
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--reference-ref", nargs="?", const=BASE_REF)
    parser.add_argument("--compare", action="store_true", help="Alternate old/new paired runs")
    parser.add_argument("--mode", choices=["ranking", "import"], default="ranking")
    parser.add_argument("--batch", type=int, default=20)
    parser.add_argument("--profile", action="store_true")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.compare and args.reference_ref:
        parser.error("--compare and --reference-ref are mutually exclusive")
    if args.repeat <= 0 or any(size <= 0 for size in args.sizes) or args.batch <= 0:
        parser.error("sizes, repeat and batch must be positive")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    implementations = [BASE_REF, None] if args.compare else [args.reference_ref]
    for reference_ref in implementations:
        run_once(20, reference_ref=reference_ref, mode=args.mode, batch=4)  # warm-up
    results = []
    for size in args.sizes:
        for repetition in range(args.repeat):
            pair = []
            order = implementations if repetition % 2 == 0 else implementations[::-1]
            for reference_ref in order:
                label = "before" if reference_ref else "after"
                result = run_once(
                    size,
                    reference_ref=reference_ref,
                    mode=args.mode,
                    batch=args.batch,
                    profile_path=args.output.with_suffix(f".{size}.{repetition}.{label}.prof")
                    if args.profile
                    else None,
                )
                result.update(implementation=label, repetition=repetition)
                pair.append(result)
                results.append(result)
                args.output.write_text(json.dumps(results, indent=2), encoding="utf-8")
                print(json.dumps(result), flush=True)
            if args.compare and pair[0]["result_sha256"] != pair[1]["result_sha256"]:
                raise AssertionError(
                    f"Old/new result mismatch at size={size}, repetition={repetition}"
                )
        for label in {item["implementation"] for item in results}:
            times = [
                item["seconds"]
                for item in results
                if item["size"] == size and item["implementation"] == label
            ]
            print(
                f"size={size} {label}: mean={statistics.mean(times):.6f}s, runs={times}", flush=True
            )


if __name__ == "__main__":
    main()
