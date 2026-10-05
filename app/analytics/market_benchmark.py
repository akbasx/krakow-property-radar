"""Known-inventory price-per-square-metre benchmarks without market claims."""

import os
import statistics
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum

from dotenv import load_dotenv

from app.models.property_listing import PropertyListing, PropertyType


class BenchmarkScope(StrEnum):
    DISTRICT = "DISTRICT"
    CITY = "CITY"
    LOCALITY = "LOCALITY"
    OVERALL = "OVERALL"


class EvidenceQuality(StrEnum):
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"


class RelativeLabel(StrEnum):
    LOWER_THAN_KNOWN_MEDIAN = "LOWER_THAN_KNOWN_MEDIAN"
    NEAR_KNOWN_MEDIAN = "NEAR_KNOWN_MEDIAN"
    HIGHER_THAN_KNOWN_MEDIAN = "HIGHER_THAN_KNOWN_MEDIAN"


@dataclass(frozen=True, slots=True)
class BenchmarkSettings:
    min_district_sample: int = 5
    min_city_sample: int = 8
    max_age_days: int = 30

    @classmethod
    def from_environment(cls) -> BenchmarkSettings:
        load_dotenv(override=False)
        settings = cls(
            min_district_sample=int(
                os.getenv("MARKET_BENCHMARK_MIN_DISTRICT_SAMPLE", "5")
            ),
            min_city_sample=int(os.getenv("MARKET_BENCHMARK_MIN_CITY_SAMPLE", "8")),
            max_age_days=int(os.getenv("MARKET_BENCHMARK_MAX_AGE_DAYS", "30")),
        )
        if min(
            settings.min_district_sample,
            settings.min_city_sample,
            settings.max_age_days,
        ) <= 0:
            raise ValueError("Market benchmark settings must be positive integers.")
        return settings


@dataclass(frozen=True, slots=True)
class InventoryObservation:
    database_id: int
    listing: PropertyListing
    last_seen_at: datetime


@dataclass(frozen=True, slots=True)
class BenchmarkStats:
    property_type: PropertyType
    scope: BenchmarkScope
    scope_name: str
    count: int
    median: float
    mean: float
    minimum: float
    maximum: float
    q1: float
    q3: float
    potential_outliers: int


@dataclass(frozen=True, slots=True)
class RelativeMetric:
    observation: InventoryObservation
    benchmark: BenchmarkStats
    listing_price_per_m2: float
    difference_pln_per_m2: float
    difference_percent: float
    label: RelativeLabel
    evidence: EvidenceQuality


def valid_price_per_m2(price_pln: int | float, area_m2: int | float) -> float | None:
    """Return a usable ratio, excluding zero and negative source values."""

    if price_pln <= 0 or area_m2 <= 0:
        return None
    return float(price_pln) / float(area_m2)


def calculate_statistics(
    values: list[float],
    *,
    property_type: PropertyType,
    scope: BenchmarkScope,
    scope_name: str,
) -> BenchmarkStats | None:
    """Calculate full-sample robust statistics and IQR outlier flags."""

    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        q1 = q3 = ordered[0]
    else:
        q1, _, q3 = statistics.quantiles(ordered, n=4, method="inclusive")
    potential_outliers = 0
    if len(ordered) >= 4:
        iqr = q3 - q1
        lower = q1 - 1.5 * iqr
        upper = q3 + 1.5 * iqr
        potential_outliers = sum(value < lower or value > upper for value in ordered)
    return BenchmarkStats(
        property_type=property_type,
        scope=scope,
        scope_name=scope_name,
        count=len(ordered),
        median=statistics.median(ordered),
        mean=statistics.fmean(ordered),
        minimum=ordered[0],
        maximum=ordered[-1],
        q1=q1,
        q3=q3,
        potential_outliers=potential_outliers,
    )


def classify_relative_difference(difference_percent: float) -> RelativeLabel:
    if difference_percent < -5:
        return RelativeLabel.LOWER_THAN_KNOWN_MEDIAN
    if difference_percent > 5:
        return RelativeLabel.HIGHER_THAN_KNOWN_MEDIAN
    return RelativeLabel.NEAR_KNOWN_MEDIAN


class BenchmarkEngine:
    """Choose the most specific sufficiently populated known-inventory segment."""

    def __init__(
        self,
        observations: list[InventoryObservation],
        settings: BenchmarkSettings | None = None,
        *,
        city: str = "Kraków",
        now: datetime | None = None,
    ) -> None:
        self.settings = settings or BenchmarkSettings()
        self.city = city
        reference = now or datetime.now(UTC)
        threshold = reference - timedelta(days=self.settings.max_age_days)
        self.observations = [
            observation
            for observation in observations
            if threshold <= observation.last_seen_at <= reference
            and valid_price_per_m2(
                observation.listing.price_pln, observation.listing.area_m2
            )
            is not None
        ]

    def statistics(
        self,
        property_type: PropertyType,
        scope: BenchmarkScope,
        scope_name: str,
    ) -> BenchmarkStats | None:
        values = [
            value
            for observation in self.observations
            if observation.listing.property_type is property_type
            and self._matches_scope(observation.listing, scope, scope_name)
            if (
                value := valid_price_per_m2(
                    observation.listing.price_pln, observation.listing.area_m2
                )
            )
            is not None
        ]
        return calculate_statistics(
            values,
            property_type=property_type,
            scope=scope,
            scope_name=scope_name,
        )

    def benchmark_for(self, listing: PropertyListing) -> BenchmarkStats | None:
        in_city = listing.city.casefold() == self.city.casefold()
        if in_city and listing.district:
            district = self.statistics(
                listing.property_type, BenchmarkScope.DISTRICT, listing.district
            )
            if district and district.count >= self.settings.min_district_sample:
                return district
        if in_city:
            city = self.statistics(
                listing.property_type, BenchmarkScope.CITY, self.city
            )
            if city and city.count >= self.settings.min_city_sample:
                return city
        else:
            locality = self.statistics(
                listing.property_type, BenchmarkScope.LOCALITY, listing.city
            )
            if locality and locality.count >= self.settings.min_district_sample:
                return locality
        return self.statistics(
            listing.property_type,
            BenchmarkScope.OVERALL,
            "All recent known inventory",
        )

    def relative_metric(
        self, observation: InventoryObservation
    ) -> RelativeMetric | None:
        value = valid_price_per_m2(
            observation.listing.price_pln, observation.listing.area_m2
        )
        benchmark = self.benchmark_for(observation.listing)
        if value is None or benchmark is None or benchmark.median <= 0:
            return None
        difference = value - benchmark.median
        percentage = (value / benchmark.median - 1) * 100
        return RelativeMetric(
            observation=observation,
            benchmark=benchmark,
            listing_price_per_m2=value,
            difference_pln_per_m2=difference,
            difference_percent=percentage,
            label=classify_relative_difference(percentage),
            evidence=evidence_quality(benchmark),
        )

    def relative_metrics(
        self, property_type: PropertyType | None = None
    ) -> list[RelativeMetric]:
        metrics = [
            metric
            for observation in self.observations
            if property_type is None
            or observation.listing.property_type is property_type
            if (metric := self.relative_metric(observation)) is not None
        ]
        return sorted(
            metrics,
            key=lambda metric: (
                metric.difference_percent,
                metric.observation.listing.source,
                metric.observation.listing.source_listing_id,
            ),
        )

    def _matches_scope(
        self, listing: PropertyListing, scope: BenchmarkScope, scope_name: str
    ) -> bool:
        if scope is BenchmarkScope.OVERALL:
            return True
        if scope is BenchmarkScope.CITY:
            return listing.city.casefold() == scope_name.casefold()
        if scope is BenchmarkScope.DISTRICT:
            return (
                listing.city.casefold() == self.city.casefold()
                and listing.district is not None
                and listing.district.casefold() == scope_name.casefold()
            )
        return (
            listing.city.casefold() != self.city.casefold()
            and listing.city.casefold() == scope_name.casefold()
        )


class SnapshotBenchmarkEngine(BenchmarkEngine):
    """Cache exact cohort statistics for one immutable ranking inventory snapshot.

    The ordinary engine remains available for callers that modify observations.
    Snapshot engines are rebuilt for each market-context run, never shared across
    imports, manual edits or time windows. Exact scope names preserve output labels.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._statistics_cache = {}

    def statistics(self, property_type, scope, scope_name):
        key = (property_type, scope, scope_name)
        if key not in self._statistics_cache:
            self._statistics_cache[key] = super().statistics(property_type, scope, scope_name)
        return self._statistics_cache[key]


def evidence_quality(benchmark: BenchmarkStats) -> EvidenceQuality:
    """Classify data coverage, never property or investment quality."""

    if benchmark.scope in {BenchmarkScope.DISTRICT, BenchmarkScope.LOCALITY}:
        if benchmark.count >= 15:
            return EvidenceQuality.HIGH
        if benchmark.count >= 5:
            return EvidenceQuality.MEDIUM
    elif benchmark.scope is BenchmarkScope.CITY and benchmark.count >= 15:
        return EvidenceQuality.MEDIUM
    return EvidenceQuality.LOW
