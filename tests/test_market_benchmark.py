"""Read-only known-inventory market benchmark tests."""

from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

from app.analytics import (
    BenchmarkEngine,
    BenchmarkScope,
    BenchmarkSettings,
    EvidenceQuality,
    InventoryObservation,
    ListingMarketContextService,
    RelativeLabel,
    calculate_statistics,
    classify_relative_difference,
    valid_price_per_m2,
)
from app.analytics.market_benchmark import evidence_quality
from app.database import ListingRepository, create_database_engine, initialize_database
from app.database.models import ListingRecord, RecommendationRecord
from app.models.property_listing import PropertyType
from app.monitoring import market_benchmark
from app.monitoring.market_benchmark import possible_duplicate_adjusted_observations
from app.sources import MockSourceAdapter

NOW = datetime(2026, 9, 17, 12, 0, tzinfo=UTC)


def observation(
    identity: str,
    *,
    property_type: PropertyType = PropertyType.APARTMENT,
    price_per_m2: int = 10_000,
    city: str = "Kraków",
    district: str | None = "Dębniki",
) -> InventoryObservation:
    original = MockSourceAdapter().fetch_listings()[0]
    listing = original.model_copy(
        update={
            "source_listing_id": identity,
            "property_type": property_type,
            "price_pln": price_per_m2 * 100,
            "area_m2": 100.0,
            "city": city,
            "district": district,
        }
    )
    return InventoryObservation(int(identity.removeprefix("id") or 0), listing, NOW)


def test_property_types_never_mix_in_benchmark_samples() -> None:
    engine = BenchmarkEngine(
        [
            observation("id1", price_per_m2=10_000),
            observation(
                "id2", property_type=PropertyType.HOUSE, price_per_m2=2_000
            ),
        ],
        now=NOW,
    )

    apartments = engine.statistics(
        PropertyType.APARTMENT, BenchmarkScope.OVERALL, "all"
    )
    houses = engine.statistics(PropertyType.HOUSE, BenchmarkScope.OVERALL, "all")

    assert apartments is not None and apartments.median == 10_000
    assert houses is not None and houses.median == 2_000


def test_statistics_median_mean_quartiles_and_outliers() -> None:
    stats = calculate_statistics(
        [1, 1, 1, 1, 100],
        property_type=PropertyType.APARTMENT,
        scope=BenchmarkScope.OVERALL,
        scope_name="all",
    )

    assert stats is not None
    assert stats.median == 1
    assert stats.mean == pytest.approx(20.8)
    assert (stats.q1, stats.q3) == (1, 1)
    assert stats.potential_outliers == 1
    assert (stats.minimum, stats.maximum) == (1, 100)


def test_inclusive_quartiles_are_deterministic() -> None:
    stats = calculate_statistics(
        [1, 2, 3, 4],
        property_type=PropertyType.HOUSE,
        scope=BenchmarkScope.OVERALL,
        scope_name="all",
    )

    assert stats is not None
    assert (stats.median, stats.mean, stats.q1, stats.q3) == (2.5, 2.5, 1.75, 3.25)


def test_insufficient_district_falls_back_to_sufficient_city() -> None:
    observations = [
        observation(f"id{index}", district="Dębniki" if index <= 4 else "Ruczaj")
        for index in range(1, 9)
    ]
    engine = BenchmarkEngine(observations, now=NOW)

    benchmark = engine.benchmark_for(observations[0].listing)

    assert benchmark is not None
    assert benchmark.scope is BenchmarkScope.CITY
    assert benchmark.count == 8


def test_sufficient_district_does_not_fall_back() -> None:
    observations = [observation(f"id{index}") for index in range(1, 6)]
    engine = BenchmarkEngine(observations, now=NOW)

    benchmark = engine.benchmark_for(observations[0].listing)

    assert benchmark is not None
    assert benchmark.scope is BenchmarkScope.DISTRICT
    assert benchmark.count == 5


def test_insufficient_city_falls_back_to_overall() -> None:
    observations = [observation(f"id{index}") for index in range(1, 5)]
    engine = BenchmarkEngine(observations, now=NOW)

    benchmark = engine.benchmark_for(observations[0].listing)

    assert benchmark is not None
    assert benchmark.scope is BenchmarkScope.OVERALL


def test_sufficient_outside_locality_is_used() -> None:
    observations = [
        observation(f"id{index}", city="Wieliczka", district=None)
        for index in range(1, 6)
    ]
    engine = BenchmarkEngine(observations, now=NOW)

    benchmark = engine.benchmark_for(observations[0].listing)

    assert benchmark is not None
    assert benchmark.scope is BenchmarkScope.LOCALITY
    assert benchmark.scope_name == "Wieliczka"


def test_listing_context_reuses_scope_label_delta_and_evidence() -> None:
    observations = [
        observation(f"id{index}", price_per_m2=value)
        for index, value in enumerate((10_000, 11_000, 12_000, 13_000, 14_000), 1)
    ]
    context = ListingMarketContextService(
        BenchmarkEngine(observations, now=NOW)
    ).evaluate(observations[0].listing, listing_id=1)

    assert context is not None
    assert context.benchmark_scope_type is BenchmarkScope.DISTRICT
    assert context.benchmark_scope_label == "D\u0119bniki, Krak\u00f3w"
    assert context.benchmark_median_price_per_m2 == 12_000
    assert context.delta_pln_per_m2 == -2_000
    assert context.delta_percent == pytest.approx(-16.6667, abs=0.001)
    assert context.relative_label is RelativeLabel.LOWER_THAN_KNOWN_MEDIAN
    assert context.evidence_quality is EvidenceQuality.MEDIUM


def test_listing_context_sensitivity_is_secondary_and_material_only() -> None:
    raw = [observation(f"id{index}", price_per_m2=10_000) for index in range(1, 6)]
    immaterial = [
        observation(f"id{index}", price_per_m2=10_100) for index in range(1, 6)
    ]
    material = [
        observation(f"id{index}", price_per_m2=11_000) for index in range(1, 6)
    ]
    raw_engine = BenchmarkEngine(raw, now=NOW)

    quiet = ListingMarketContextService(
        raw_engine, BenchmarkEngine(immaterial, now=NOW)
    ).evaluate(raw[0].listing)
    changed = ListingMarketContextService(
        raw_engine, BenchmarkEngine(material, now=NOW)
    ).evaluate(raw[0].listing)

    assert quiet is not None and quiet.sensitivity_material is False
    assert changed is not None and changed.sensitivity_material is True
    assert changed.benchmark_median_price_per_m2 == 10_000
    assert changed.duplicate_sensitivity_median == 11_000
    assert changed.duplicate_sensitivity_delta_percent == pytest.approx(10)


def test_listing_context_unavailable_without_valid_inventory() -> None:
    listing = observation("id1").listing

    context = ListingMarketContextService(
        BenchmarkEngine([], now=NOW)
    ).evaluate(listing)

    assert context is None


@pytest.mark.parametrize(
    ("price", "area"),
    [(0, 10), (-1, 10), (100, 0), (100, -1)],
)
def test_nonpositive_price_or_area_is_excluded(price: int, area: int) -> None:
    assert valid_price_per_m2(price, area) is None


@pytest.mark.parametrize(
    ("difference", "label"),
    [
        (-5.01, RelativeLabel.LOWER_THAN_KNOWN_MEDIAN),
        (-5, RelativeLabel.NEAR_KNOWN_MEDIAN),
        (5, RelativeLabel.NEAR_KNOWN_MEDIAN),
        (5.01, RelativeLabel.HIGHER_THAN_KNOWN_MEDIAN),
    ],
)
def test_relative_classification_uses_five_percent_tolerance(
    difference: float, label: RelativeLabel
) -> None:
    assert classify_relative_difference(difference) is label


@pytest.mark.parametrize(
    ("scope", "count", "expected"),
    [
        (BenchmarkScope.DISTRICT, 15, EvidenceQuality.HIGH),
        (BenchmarkScope.LOCALITY, 5, EvidenceQuality.MEDIUM),
        (BenchmarkScope.CITY, 15, EvidenceQuality.MEDIUM),
        (BenchmarkScope.CITY, 8, EvidenceQuality.LOW),
        (BenchmarkScope.OVERALL, 30, EvidenceQuality.LOW),
    ],
)
def test_evidence_quality_rules(scope, count, expected) -> None:
    stats = calculate_statistics(
        [10_000.0] * count,
        property_type=PropertyType.APARTMENT,
        scope=scope,
        scope_name="scope",
    )
    assert stats is not None
    assert evidence_quality(stats) is expected


def test_cli_is_read_only_and_does_not_touch_scoring(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    class FixtureClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW if tz is not None else NOW.replace(tzinfo=None)

    engine = create_database_engine(f"sqlite:///{tmp_path / 'benchmark.db'}")
    initialize_database(engine)
    repository = ListingRepository(sessionmaker(engine, expire_on_commit=False))
    for index in range(1, 9):
        repository.upsert_observation(observation(f"id{index}").listing, observed_at=NOW)
    with repository.session_factory() as session:
        before = session.scalar(select(func.count()).select_from(ListingRecord))
        recommendations_before = session.scalar(
            select(func.count()).select_from(RecommendationRecord)
        )
        assert all(
            record.opportunity_score is None
            for record in session.scalars(select(ListingRecord))
        )
    monkeypatch.setattr(market_benchmark.Path, "is_file", lambda self: True)
    monkeypatch.setattr(market_benchmark, "create_database_engine", lambda *args: engine)
    monkeypatch.setattr(market_benchmark, "datetime", FixtureClock)

    assert market_benchmark.main(["--limit", "2"]) == 0

    assert "known inventory" in capsys.readouterr().out.casefold()
    with repository.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(ListingRecord)) == before
        assert (
            session.scalar(select(func.count()).select_from(RecommendationRecord))
            == recommendations_before
        )
        assert all(
            record.opportunity_score is None
            for record in session.scalars(select(ListingRecord))
        )
    engine.dispose()


def test_environment_settings_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "MARKET_BENCHMARK_MIN_DISTRICT_SAMPLE",
        "MARKET_BENCHMARK_MIN_CITY_SAMPLE",
        "MARKET_BENCHMARK_MAX_AGE_DAYS",
    ):
        monkeypatch.delenv(name, raising=False)

    assert BenchmarkSettings.from_environment() == BenchmarkSettings(5, 8, 30)


def test_possible_duplicate_sensitivity_reduces_sample_without_mutating_raw() -> None:
    first = observation("id1")
    second = observation("id2")
    second = InventoryObservation(
        second.database_id,
        second.listing.model_copy(
            update={
                "source": "nieruchomosci_online",
                "district": None,
                "floor": None,
                "construction_year": None,
            }
        ),
        second.last_seen_at,
    )
    first = InventoryObservation(
        first.database_id,
        first.listing.model_copy(
            update={
                "source": "otodom",
                "district": None,
                "floor": None,
                "construction_year": None,
            }
        ),
        first.last_seen_at,
    )
    raw = [first, second]

    adjusted = possible_duplicate_adjusted_observations(raw)

    assert len(raw) == 2
    assert len(adjusted) == 1


def test_possible_sensitivity_avoids_transitive_bridge_collapse() -> None:
    items = []
    for index, area in enumerate((80.0, 80.4, 80.8), 1):
        item = observation(f"id{index}")
        items.append(
            InventoryObservation(
                item.database_id,
                item.listing.model_copy(
                    update={
                        "source": f"source-{index}",
                        "district": None,
                        "floor": None,
                        "construction_year": None,
                        "area_m2": area,
                        "price_pln": 800_000,
                    }
                ),
                item.last_seen_at,
            )
        )

    adjusted = possible_duplicate_adjusted_observations(items)

    assert len(adjusted) == 2
