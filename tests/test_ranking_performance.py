"""Exact historical equivalence of the read-only ranking optimization."""

from dataclasses import asdict
from datetime import timedelta
from random import Random
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from sqlalchemy import event, select

from app.analytics import BenchmarkSettings
from app.analytics.market_benchmark import BenchmarkScope, SnapshotBenchmarkEngine
from app.config_loader import load_search_profile
from app.database.models import ManualListingEnrichment, RecommendationRecord
from app.deduplication import ListingSnapshot, find_possible_duplicates, group_possible_duplicates
from app.models.property_listing import PropertyType
from app.monitoring.buyer_ranking import format_buyer_ranking
from app.monitoring.market_benchmark import build_market_context_service
from app.monitoring.top_picks import format_candidates
from app.recommendations.formatter import format_recommendation
from app.recommendations.service import RecommendationService
from benchmarks.buyer_ranking import (
    NOW,
    ROOT,
    canonical_candidates,
    generated_listing,
    run_once,
    synthetic_repository,
)
from benchmarks.ranking_reference import BASE_REF, historical_module, ranking_implementation


@pytest.fixture(autouse=True)
def historical_presentation_policy():
    # This module verifies the earlier performance optimization against its
    # historical semantics. Current presentation policy has dedicated regression
    # coverage in test_recommendation_duplicates; scoring/context stay comparable.
    old = historical_module("app/recommendations/service.py")
    with patch.object(
        RecommendationService, "_suppress_near_duplicates",
        staticmethod(old.RecommendationService._suppress_near_duplicates),
    ):
        yield


@pytest.fixture(scope="module")
def inventory():
    with synthetic_repository(140) as (repository, engine):
        with repository.session_factory.begin() as session:
            # Multiple deliveries including exact timestamp ties. No real sends.
            for listing_id in range(1, 141, 3):
                for score, age in ((90, 25), (80, 1), (10, 1)):
                    session.add(
                        RecommendationRecord(
                            listing_id=listing_id,
                            recommended_at=NOW - timedelta(days=age),
                            score=score,
                            price_pln=700_000,
                            tier="NORMAL",
                            features='["has_parking"]',
                        )
                    )
            # Facts on a nonrepresentative must never be accidentally combined.
            session.add(
                ManualListingEnrichment(
                    listing_id=2,
                    parking_status="not_available",
                    verified_at=NOW,
                    updated_at=NOW,
                )
            )
        yield repository, engine


@pytest.mark.parametrize(
    "options",
    [
        {"buyer_report": True},
        {"buyer_report": True, "preserve_possible_duplicates": True},
        {"buyer_only": True},
        {},
        {"min_score": 80},
        {"min_score": 0},
        {"buyer_report": True, "buyer_only": True},
        {"buyer_report": True, "property_type": PropertyType.APARTMENT},
        {"buyer_report": True, "property_type": PropertyType.HOUSE},
    ],
)
@pytest.mark.parametrize("limit", [1, 5, 200])
def test_exact_ranking_and_filter_equivalence(inventory, options, limit):
    repository, _engine = inventory
    profile = load_search_profile(ROOT / "config/search_profile.yaml")
    results = []
    decisions = []
    presentations = []
    with patch(
        "app.analytics.BenchmarkSettings.from_environment", return_value=BenchmarkSettings()
    ):
        for reference_ref in (BASE_REF, None):
            with ranking_implementation(reference_ref) as service_class:
                service = service_class(repository, profile)
                evaluations = []
                evaluate = service.filter.evaluate

                def recorded(listing, evaluate=evaluate, evaluations=evaluations):
                    result = evaluate(listing)
                    evaluations.append((listing.source, listing.source_listing_id, asdict(result)))
                    return result

                service.filter.evaluate = recorded
                candidates = service.candidates(now=NOW, limit=limit, **options)
                results.append(canonical_candidates(candidates))
                decisions.append(evaluations)
                presentations.append(
                    (
                        format_buyer_ranking(candidates),
                        format_candidates(candidates),
                        [format_recommendation(candidate) for candidate in candidates],
                    )
                )
    # Every field: listing/enrichment, decisions/reasons, score components and
    # explanations, rank/order, class/confidence, full market/sensitivity, overlaps.
    assert results[0] == results[1]
    assert decisions[0] == decisions[1]
    assert presentations[0] == presentations[1]


@pytest.mark.parametrize("missing", ["manual_listing_enrichments", "property_cluster_members"])
def test_ranking_preserves_legacy_missing_optional_schema(missing):
    from sqlalchemy import text

    with (
        synthetic_repository(30, clusters=False) as (repository, engine),
        patch("app.analytics.BenchmarkSettings.from_environment", return_value=BenchmarkSettings()),
    ):
        with engine.begin() as connection:
            connection.execute(text(f"DROP TABLE {missing}"))
        results = []
        for reference_ref in (BASE_REF, None):
            with ranking_implementation(reference_ref) as service_class:
                service = service_class(
                    repository, load_search_profile(ROOT / "config/search_profile.yaml")
                )
                results.append(canonical_candidates(service.buyer_ranking_candidates(now=NOW)))
        assert results[0] == results[1]


def test_exact_market_cohorts_and_snapshot_cache(inventory):
    repository, _engine = inventory
    with ranking_implementation(BASE_REF):
        from app.monitoring.market_benchmark import build_market_context_service as old_build

        old = old_build(repository, BenchmarkSettings(), now=NOW)
    new = build_market_context_service(repository, BenchmarkSettings(), now=NOW)
    for raw_old, raw_new in (
        (old.raw_engine, new.raw_engine),
        (old.adjusted_engine, new.adjusted_engine),
    ):
        assert isinstance(raw_new, SnapshotBenchmarkEngine)
        for observation in raw_old.observations:
            first = old.evaluate(observation.listing, listing_id=observation.database_id)
            second = new.evaluate(observation.listing, listing_id=observation.database_id)
            assert (asdict(first) if first else None) == (asdict(second) if second else None)
        for property_type in PropertyType:
            for scope in BenchmarkScope:
                for name in ("Kraków", "KRAKÓW", "Dębniki", "dębniki", "Skawina", "absent"):
                    first = raw_old.statistics(property_type, scope, name)
                    second = raw_new.statistics(property_type, scope, name)
                    assert (asdict(first) if first else None) == (
                        asdict(second) if second else None
                    )
                    assert raw_new.statistics(property_type, scope, name) is second


@pytest.mark.parametrize(
    "options",
    [
        {},
        {"min_score": 75},
        {"min_score": 101},
        {"include_same_source": False},
        {"listing_id": 4},
        {"listing_ids": {3, 15}},
        {"listing_ids": set()},
        {"listing_id": 4, "listing_ids": {3}},
        {"cluster_ids_by_listing_id": {1: 2, 2: 2, 3: 5}},
    ],
)
def test_exact_review_pairs_and_boundary_orientation(options):
    areas = [60.0, 60.1, 60.2, 60.5, 60.50000000000001, 61.0, float("inf")]
    snapshots = [
        ListingSnapshot(
            index + 1,
            generated_listing(index).model_copy(
                update={
                    "city": "Kraków" if index % 2 else "KRAKOW",
                    "district": None,
                    "rooms": 3,
                    "construction_year": None,
                    "area_m2": area,
                    "price_pln": 600_000 + (index % 3) * 1000,
                }
            ),
            NOW,
        )
        for index, area in enumerate(areas * 4)
    ]
    # Input is deliberately reversed; area and DB-ID order differ.
    snapshots.reverse()
    old = historical_module("app/deduplication/cross_source.py")
    assert [asdict(pair) for pair in find_possible_duplicates(snapshots, **options)] == [
        asdict(pair) for pair in old.find_possible_duplicates(snapshots, **options)
    ]
    new_groups = group_possible_duplicates(snapshots)
    assert [[item.database_id for item in group] for group in new_groups] == [
        [item.database_id for item in group] for group in old.group_possible_duplicates(snapshots)
    ]


def test_ranking_read_query_count_is_bounded(inventory):
    repository, engine = inventory
    statements = []

    def query(_connection, _cursor, statement, _parameters, _context, _many):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", query)
    try:
        with patch(
            "app.analytics.BenchmarkSettings.from_environment", return_value=BenchmarkSettings()
        ):
            service = RecommendationService(
                repository, load_search_profile(ROOT / "config/search_profile.yaml")
            )
            service.buyer_ranking_candidates(now=NOW, limit=200)
    finally:
        event.remove(engine, "before_cursor_execute", query)
    assert len(statements) <= 15
    assert not any("FROM recommendations" in statement for statement in statements)
    assert all(
        statement.lstrip().upper().startswith(("SELECT", "PRAGMA")) for statement in statements
    )


def test_new_run_observes_changed_manual_facts(inventory):
    repository, _engine = inventory
    with repository.session_factory.begin() as session:
        manual = session.scalar(
            select(ManualListingEnrichment).where(ManualListingEnrichment.listing_id == 24)
        )
        original = manual.parking_status
        manual.parking_status = "not_available"
    try:
        # A new ranking must not retain enrichment/statistics from previous tests.
        profile = load_search_profile(ROOT / "config/search_profile.yaml")
        with patch(
            "app.analytics.BenchmarkSettings.from_environment", return_value=BenchmarkSettings()
        ):
            new = RecommendationService(repository, profile).buyer_ranking_candidates(
                now=NOW, limit=200, preserve_possible_duplicates=True
            )
        assert 24 not in {candidate.database_id for candidate in new}
    finally:
        with repository.session_factory.begin() as session:
            session.scalar(
                select(ManualListingEnrichment).where(ManualListingEnrichment.listing_id == 24)
            ).parking_status = original


def test_small_full_import_summary_equivalence():
    old = run_once(30, mode="import", batch=6, reference_ref=BASE_REF)
    new = run_once(30, mode="import", batch=6)
    assert old["result_sha256"] == new["result_sha256"]


def test_complete_link_grouping_preserves_ambiguity_and_dense_graphs():
    from app.deduplication import cross_source

    old = historical_module("app/deduplication/cross_source.py")
    random = Random(20261005)
    snapshots = [ListingSnapshot(i, generated_listing(i), NOW) for i in range(30)]
    for probability in (0, 0.1, 0.5, 1):
        for _repetition in range(5):
            pairs = [
                SimpleNamespace(listing_a=first, listing_b=second)
                for index, first in enumerate(snapshots)
                for second in snapshots[index + 1 :]
                if random.random() < probability
            ]
            with (
                patch.object(old, "find_possible_duplicates", return_value=pairs),
                patch.object(cross_source, "find_possible_duplicates", return_value=pairs),
            ):
                first = old.group_possible_duplicates(snapshots)
                second = group_possible_duplicates(snapshots)
            assert [[item.database_id for item in group] for group in first] == [
                [item.database_id for item in group] for group in second
            ]


def test_empty_eligible_inventory_does_not_require_delivery_history():
    from sqlalchemy import text

    # All these generated rows are too small. The old code never consulted
    # recommendation history in this case, including on a partial legacy DB.
    with (
        synthetic_repository(8) as (repository, engine),
        patch("app.analytics.BenchmarkSettings.from_environment", return_value=BenchmarkSettings()),
    ):
        with engine.begin() as connection:
            connection.execute(text("DROP TABLE recommendations"))
        for reference_ref in (BASE_REF, None):
            with ranking_implementation(reference_ref) as service_class:
                service = service_class(
                    repository, load_search_profile(ROOT / "config/search_profile.yaml")
                )
                assert service.candidates(now=NOW) == []
