"""Reusable neutral market context for one known-inventory listing."""

from dataclasses import dataclass
from datetime import UTC, datetime

from app.analytics.market_benchmark import (
    BenchmarkEngine,
    BenchmarkScope,
    EvidenceQuality,
    InventoryObservation,
    RelativeLabel,
)
from app.models.property_listing import PropertyListing, PropertyType

SENSITIVITY_MATERIALITY_PERCENT = 2.0


@dataclass(frozen=True, slots=True)
class ListingMarketContext:
    """One listing compared neutrally with its best known-inventory scope."""

    listing_id: int | None
    property_type: PropertyType
    listing_price_per_m2: float
    benchmark_scope_type: BenchmarkScope
    benchmark_scope_label: str
    benchmark_sample_size: int
    benchmark_median_price_per_m2: float
    benchmark_mean_price_per_m2: float
    delta_pln_per_m2: float
    delta_percent: float
    relative_label: RelativeLabel
    evidence_quality: EvidenceQuality
    duplicate_sensitivity_sample_size: int | None = None
    duplicate_sensitivity_median: float | None = None
    duplicate_sensitivity_delta_percent: float | None = None
    sensitivity_material: bool = False
    caveat: str = "Known-inventory comparison only; not a valuation."


class ListingMarketContextService:
    """Reuse raw and sensitivity benchmark engines across listing evaluations."""

    def __init__(
        self,
        raw_engine: BenchmarkEngine,
        adjusted_engine: BenchmarkEngine | None = None,
    ) -> None:
        self.raw_engine = raw_engine
        self.adjusted_engine = adjusted_engine

    def evaluate(
        self, listing: PropertyListing, *, listing_id: int | None = None
    ) -> ListingMarketContext | None:
        observation = next(
            (
                item
                for item in self.raw_engine.observations
                if (listing_id is not None and item.database_id == listing_id)
                or (
                    item.listing.source == listing.source
                    and item.listing.source_listing_id == listing.source_listing_id
                )
            ),
            InventoryObservation(
                database_id=listing_id or 0,
                listing=listing,
                last_seen_at=datetime.now(UTC),
            ),
        )
        listing_id = observation.database_id or listing_id
        metric = self.raw_engine.relative_metric(observation)
        if metric is None:
            return None

        adjusted = (
            self.adjusted_engine.relative_metric(observation)
            if self.adjusted_engine is not None
            else None
        )
        adjusted_count = None
        adjusted_median = None
        adjusted_delta = None
        material = False
        if adjusted is not None:
            adjusted_count = adjusted.benchmark.count
            adjusted_median = adjusted.benchmark.median
            adjusted_delta = (
                adjusted_median / metric.benchmark.median - 1
            ) * 100
            material = (
                abs(adjusted_delta) >= SENSITIVITY_MATERIALITY_PERCENT
                or adjusted.label is not metric.label
            )

        return ListingMarketContext(
            listing_id=listing_id,
            property_type=listing.property_type,
            listing_price_per_m2=metric.listing_price_per_m2,
            benchmark_scope_type=metric.benchmark.scope,
            benchmark_scope_label=_scope_label(
                metric.benchmark.scope, metric.benchmark.scope_name
            ),
            benchmark_sample_size=metric.benchmark.count,
            benchmark_median_price_per_m2=metric.benchmark.median,
            benchmark_mean_price_per_m2=metric.benchmark.mean,
            delta_pln_per_m2=metric.difference_pln_per_m2,
            delta_percent=metric.difference_percent,
            relative_label=metric.label,
            evidence_quality=metric.evidence,
            duplicate_sensitivity_sample_size=adjusted_count,
            duplicate_sensitivity_median=adjusted_median,
            duplicate_sensitivity_delta_percent=adjusted_delta,
            sensitivity_material=material,
        )


def _scope_label(scope: BenchmarkScope, name: str) -> str:
    if scope is BenchmarkScope.DISTRICT:
        return f"{name}, Kraków"
    return name


def relative_label_text(label: RelativeLabel) -> str:
    """Return neutral presentation text for a relative benchmark label."""

    return {
        RelativeLabel.LOWER_THAN_KNOWN_MEDIAN: "Below known-inventory median",
        RelativeLabel.NEAR_KNOWN_MEDIAN: "Near known-inventory median",
        RelativeLabel.HIGHER_THAN_KNOWN_MEDIAN: "Above known-inventory median",
    }[label]
