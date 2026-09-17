"""Read-only analytics over locally known property inventory."""

from app.analytics.market_benchmark import (
    BenchmarkEngine,
    BenchmarkScope,
    BenchmarkSettings,
    BenchmarkStats,
    EvidenceQuality,
    InventoryObservation,
    RelativeLabel,
    RelativeMetric,
    calculate_statistics,
    classify_relative_difference,
    valid_price_per_m2,
)

__all__ = [
    "BenchmarkEngine",
    "BenchmarkScope",
    "BenchmarkSettings",
    "BenchmarkStats",
    "EvidenceQuality",
    "InventoryObservation",
    "RelativeLabel",
    "RelativeMetric",
    "calculate_statistics",
    "classify_relative_difference",
    "valid_price_per_m2",
]
