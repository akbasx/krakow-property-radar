"""Synthetic SQLite assignment benchmark, runnable with ``python -m benchmarks...``.

Use --reference-ref <git revision> to profile an unchanged historical matcher.
All database files live in a TemporaryDirectory; no environment or network is used.
"""

import argparse
import cProfile
import hashlib
import importlib.util
import json
import pstats
import subprocess
import sys
import tempfile
from collections import Counter
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import perf_counter
from unittest.mock import patch

from sqlalchemy import event, select
from sqlalchemy.orm import sessionmaker

from app.analytics.market_benchmark import BenchmarkSettings
from app.config_loader import load_search_profile
from app.database import ListingRepository, create_database_engine, initialize_database
from app.database.conversion import listing_to_record
from app.database.models import PropertyCluster, PropertyClusterMember
from app.deduplication import cross_source
from app.filters import HardFilterEngine
from app.inventory import service as inventory_service
from app.inventory.models import InventorySeed
from app.models.property_listing import PropertyListing
from app.recommendations import service as recommendation_service

NOW = datetime(2026, 9, 1, tzinfo=UTC)
SOURCES = ("otodom", "morizon", "gratka", "nieruchomosci_online", "domiporta")


class BenchmarkDatetime(datetime):
    @classmethod
    def now(cls, tz=None):
        fixed = NOW + timedelta(days=1)
        return fixed.replace(tzinfo=None) if tz is None else fixed.astimezone(tz)


def generated_listing(identity: int, *, property_id: int | None = None) -> PropertyListing:
    property_id = identity if property_id is None else property_id
    return PropertyListing(
        source=SOURCES[identity % len(SOURCES)],
        source_listing_id=f"synthetic-{identity}",
        url=f"https://example.invalid/{identity}",
        title=f"Sunny garden residence property {property_id}",
        transaction_type="sale",
        property_type="house" if property_id % 5 == 0 else "apartment",
        market_type="secondary",
        price_pln=650_000 + (property_id % 80) * 2_000,
        area_m2=70.0 + (property_id % 1_000) / 10,
        rooms=3 + property_id % 3,
        city=("Kraków", "Skawina", "Wieliczka")[property_id % 3],
        district=f"District {property_id % 7}",
        street=f"Street {property_id}",
        floor=property_id % 4,
        construction_year=2015 + property_id % 10,
        condition="modern",
        has_parking=True,
        has_garden=True,
        fetched_at=NOW,
    )


def reference_module(ref: str | None):
    if ref is None:
        return cross_source
    source = subprocess.run(
        ["git", "show", f"{ref}:app/deduplication/cross_source.py"],
        check=True, capture_output=True, encoding="utf-8",
    ).stdout
    name = "_benchmark_reference_clustering"
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader=None))
    sys.modules[name] = module
    exec(compile(source, f"{ref}:cross_source.py", "exec"), module.__dict__)
    return module


def populate(factory, size: int) -> None:
    """Preexisting singleton memberships make setup independent of assignment speed."""
    with factory.begin() as session:
        records = [
            listing_to_record(generated_listing(i), first_seen_at=NOW, last_seen_at=NOW)
            for i in range(size)
        ]
        session.add_all(records)
        clusters = [PropertyCluster(created_at=NOW, updated_at=NOW) for _ in records]
        session.add_all(clusters)
        session.flush()
        session.add_all([
            PropertyClusterMember(
                cluster_id=cluster.id, listing_id=record.id,
                match_type="EXACT", match_score=100,
                evidence_json='{"positive": ["cluster seed"], "conflicts": []}',
                created_at=NOW,
            )
            for cluster, record in zip(clusters, records, strict=True)
        ])


def stored_result(factory):
    with factory() as session:
        return [tuple(row) for row in session.execute(
            select(
                PropertyClusterMember.cluster_id, PropertyClusterMember.listing_id,
                PropertyClusterMember.match_type, PropertyClusterMember.match_score,
                PropertyClusterMember.evidence_json,
            ).order_by(PropertyClusterMember.listing_id)
        )]


def run_case(
    size: int, inserted: int, module, *, profile: bool = False, mode: str = "assignment",
    progress: bool = False,
) -> dict:
    with tempfile.TemporaryDirectory(prefix="radar-clustering-") as directory:
        engine = create_database_engine(f"sqlite:///{Path(directory) / 'synthetic.db'}")
        try:
            initialize_database(engine)
            factory = sessionmaker(engine, expire_on_commit=False)
            populate(factory, size)
            repository = ListingRepository(factory)
            service = module.ClusterService(factory)
            measurements = Counter()
            summary = None
            phase = "insertion"

            def sql_started(conn, cursor, statement, parameters, context, executemany):
                context._benchmark_started = perf_counter()
                measurements[f"{phase}_queries"] += 1
                kind = "read" if statement.lstrip().upper().startswith("SELECT") else "write"
                context._benchmark_kind = kind
                measurements[f"{phase}_{kind}_queries"] += 1

            def sql_finished(conn, cursor, statement, parameters, context, executemany):
                elapsed = perf_counter() - context._benchmark_started
                measurements[f"{phase}_sql_seconds"] += elapsed
                measurements[f"{phase}_sql_{context._benchmark_kind}_seconds"] += elapsed

            def measured_compare(a, b):
                started = perf_counter()
                result = original_compare(a, b)
                prefix = "" if phase == "assignment" else "review_"
                measurements[f"{prefix}comparison_seconds"] += perf_counter() - started
                measurements[f"{prefix}comparisons"] += 1
                return result

            def measured_conversion(record):
                measurements["converted_rows"] += 1
                return original_conversion(record)

            def measured_assignment(self, source, identity):
                nonlocal phase
                previous_phase = phase
                phase = "assignment"
                begin = perf_counter()
                try:
                    return original_assignment(self, source, identity)
                finally:
                    measurements["assignment_seconds"] += perf_counter() - begin
                    measurements["assignments"] += 1
                    if progress and measurements["assignments"] % 25 == 0:
                        print(json.dumps({
                            "progress": measurements["assignments"], "inventory": size,
                            "elapsed_seconds": perf_counter() - started,
                        }), flush=True)
                    phase = previous_phase

            def measured_upsert(*args, **kwargs):
                nonlocal phase
                previous_phase = phase
                phase = "insertion"
                begin = perf_counter()
                try:
                    return original_upsert(*args, **kwargs)
                finally:
                    measurements["insertion_seconds"] += perf_counter() - begin
                    phase = previous_phase

            original_compare = module.compare_listings
            original_conversion = module.record_to_listing
            original_assignment = module.ClusterService.assign_listing
            original_upsert = repository.upsert_seeded_inventory
            event.listen(engine, "before_cursor_execute", sql_started)
            event.listen(engine, "after_cursor_execute", sql_finished)
            profiler = cProfile.Profile()
            if profile:
                profiler.enable()
            started = perf_counter()
            with (
                patch.object(module, "compare_listings", measured_compare),
                patch.object(module, "record_to_listing", measured_conversion),
                patch.object(module.ClusterService, "assign_listing", measured_assignment),
                patch.object(repository, "upsert_seeded_inventory", measured_upsert),
            ):
                items = []
                for offset in range(inserted):
                    identity = size + offset
                    property_id = offset % size if offset % 2 == 0 else identity
                    item = generated_listing(identity, property_id=property_id)
                    if offset % 2 == 0:
                        item = item.model_copy(update={
                            "source": SOURCES[(property_id + 1) % len(SOURCES)]
                        })
                    items.append(item)
                if mode == "import":
                    importer = inventory_service.InventoryService(
                        repository,
                        HardFilterEngine(load_search_profile("config/search_profile.yaml")),
                    )
                    original_score = importer.scorer.score

                    def measured_score(*args, **kwargs):
                        begin = perf_counter()
                        try:
                            return original_score(*args, **kwargs)
                        finally:
                            measurements["scoring_seconds"] += perf_counter() - begin

                    phase = "import"
                    # Avoid reading .env; this benchmark never performs delivery.
                    with (
                        patch.object(inventory_service, "ClusterService", module.ClusterService),
                        patch.object(inventory_service, "datetime", BenchmarkDatetime),
                        patch.object(recommendation_service, "datetime", BenchmarkDatetime),
                        patch.object(BenchmarkSettings, "from_environment",
                                     return_value=BenchmarkSettings()),
                        patch.object(importer.scorer, "score", measured_score),
                        patch.object(recommendation_service.RecommendationSettings,
                                     "from_environment",
                                     return_value=recommendation_service.RecommendationSettings(
                                         max_age_days=36500,
                                     )),
                    ):
                        summary = importer.import_seeds(
                            [InventorySeed(item, NOW) for item in items]
                        )
                    measurements["accepted"] = summary.created + summary.updated
                else:
                    for item in items:
                        repository.upsert_seeded_inventory(
                            item, first_seen_at=NOW, last_seen_at=NOW
                        )
                        service.assign_listing(item.source, item.source_listing_id)
            measurements["total_seconds"] = perf_counter() - started
            if profile:
                profiler.disable()
                pstats.Stats(profiler).strip_dirs().sort_stats("cumulative").print_stats(25)
            event.remove(engine, "before_cursor_execute", sql_started)
            event.remove(engine, "after_cursor_execute", sql_finished)
            result = stored_result(factory)
            summary_payload = asdict(summary) if summary is not None else None
            if summary_payload is not None:
                # dataclasses.asdict reconstructs Counter from (key, value)
                # pairs as elements rather than a mapping; serialize it explicitly.
                summary_payload["filter_counts"] = dict(summary.filter_counts)
            return {
                "inventory": size, "inserted": inserted, "mode": mode,
                "import_summary": summary_payload,
                **dict(measurements),
                "clusters": len({row[0] for row in result}),
                "memberships": len(result),
                "result_sha256": hashlib.sha256(json.dumps(result).encode()).hexdigest(),
            }
        finally:
            engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sizes", type=int, nargs="+", default=[20, 500, 1000, 4300])
    parser.add_argument("--inserted", type=int, default=200)
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--reference-ref")
    parser.add_argument("--profile", action="store_true")
    parser.add_argument("--progress", action="store_true")
    parser.add_argument("--mode", choices=("assignment", "import"), default="assignment")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    module = reference_module(args.reference_ref)
    results = []
    # Unreported warm-up exercises mapper/query compilation on disposable data.
    run_case(10, 2, module, mode=args.mode)
    for size in args.sizes:
        for repetition in range(args.repeat):
            result = run_case(size, args.inserted, module, profile=args.profile,
                              mode=args.mode, progress=args.progress)
            result["repetition"] = repetition + 1
            results.append(result)
            print(json.dumps(result), flush=True)
            if args.output:
                args.output.parent.mkdir(parents=True, exist_ok=True)
                args.output.write_text(json.dumps(results, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
