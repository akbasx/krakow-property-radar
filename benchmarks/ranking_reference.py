"""Load the exact historical read-only pipeline from a pinned git commit.

The modules have separate namespaces; patches are scoped and restored. No checkout,
production import command, environment file, database or network access is used.
"""

import subprocess
import sys
from contextlib import ExitStack, contextmanager
from functools import lru_cache
from pathlib import Path
from types import ModuleType
from unittest.mock import patch

BASE_REF = "2a85b9b63232f6875dc541686cc095e5ee045404"
ROOT = Path(__file__).resolve().parents[1]


@lru_cache
def historical_module(path, ref=BASE_REF):
    source = subprocess.run(
        ["git", "show", f"{ref}:{path}"],
        cwd=ROOT,
        check=True,
        capture_output=True,
        encoding="utf-8",
    ).stdout
    name = f"benchmarks._reference_{ref}_{path.replace('/', '_').replace('.', '_')}"
    module = ModuleType(name)
    sys.modules[name] = module  # dataclasses resolve their defining module
    exec(compile(source, f"{ref}:{path}", "exec"), module.__dict__)
    # Keep shared enum identities: production consumers use `is` checks, and
    # these enums are unchanged at the pinned base. Only computations are old.
    if path == "app/analytics/market_benchmark.py":
        from app.analytics import market_benchmark

        for symbol in ("BenchmarkScope", "EvidenceQuality", "RelativeLabel"):
            setattr(module, symbol, getattr(market_benchmark, symbol))
    elif path == "app/deduplication/cross_source.py":
        from app.deduplication import cross_source

        module.MatchType = cross_source.MatchType
    elif path == "app/recommendations/service.py":
        from app.recommendations import service

        module.RecommendationCategory = service.RecommendationCategory
    return module


@contextmanager
def ranking_implementation(reference_ref=None):
    from app.inventory import service as inventory
    from app.monitoring import market_benchmark as market
    from app.recommendations import service

    if reference_ref is None:
        yield service.RecommendationService
        return
    old_duplicates = historical_module("app/deduplication/cross_source.py", reference_ref)
    old_stats = historical_module("app/analytics/market_benchmark.py", reference_ref)
    old_context = historical_module("app/analytics/listing_market_context.py", reference_ref)
    old_market = historical_module("app/monitoring/market_benchmark.py", reference_ref)
    old_manual = historical_module("app/manual_enrichment.py", reference_ref)
    old_service = historical_module("app/recommendations/service.py", reference_ref)
    with ExitStack() as stack:
        for module, symbol, value in (
            (old_market, "BenchmarkEngine", old_stats.BenchmarkEngine),
            (old_market, "ListingMarketContextService", old_context.ListingMarketContextService),
            (old_market, "group_possible_duplicates", old_duplicates.group_possible_duplicates),
            (old_service, "group_possible_duplicates", old_duplicates.group_possible_duplicates),
            (old_service, "effective_listing", old_manual.effective_listing),
            (market, "build_market_context_service", old_market.build_market_context_service),
            (inventory, "RecommendationService", old_service.RecommendationService),
            (inventory, "find_possible_duplicates", old_duplicates.find_possible_duplicates),
        ):
            stack.enter_context(patch.object(module, symbol, value))
        # Instrumentation can access the actual defining modules for each mode.
        yield old_service.RecommendationService


def measured_modules(reference_ref=None):
    if reference_ref:
        return [
            historical_module(path, reference_ref)
            for path in (
                "app/deduplication/cross_source.py",
                "app/analytics/market_benchmark.py",
            )
        ]
    from app.analytics import market_benchmark
    from app.deduplication import cross_source

    return [cross_source, market_benchmark]
