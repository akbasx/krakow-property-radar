"""Compare assignment and persisted evidence with the frozen original algorithm."""

import json
import math
import random
from datetime import timedelta

import pytest
from sqlalchemy import event, select
from sqlalchemy.orm import sessionmaker

from app.database import ListingRepository, create_database_engine, initialize_database
from app.database.models import ListingRecord, PropertyClusterMember
from app.deduplication.cross_source import (
    ClusterService,
    ListingSnapshot,
    find_possible_duplicates,
)
from benchmarks.duplicate_clustering import NOW, generated_listing, stored_result
from tests.clustering_reference import ReferenceClusterService


def variants():
    base = generated_listing(1)
    changes = [
        {}, {},  # identical properties, distinct cross-source identities
        {"floor": None, "district": None, "street": None, "construction_year": None},
        {"floor": None, "district": None, "street": None, "construction_year": None},
        {"property_type": "house"},
        {"city": "Elsewhere"},
        {"area_m2": base.area_m2 + 5},
        {"area_m2": base.area_m2 + 0.5},
        {"area_m2": math.nextafter(base.area_m2 + 0.5, math.inf)},
        {"area_m2": base.area_m2 - 0.5},
        {"rooms": 7}, {"floor": 9}, {"construction_year": 1900},
        {"city": "SKAWINA", "street": "ul. Street 1"},
        {"price_pln": 2_000_000},  # price must never block confirmed matches
        {"has_parking": False, "condition": "needs_renovation"},
        {"area_m2": math.inf}, {"area_m2": math.inf},
    ]
    items = []
    for index, change in enumerate(changes, start=1):
        data = base.model_dump(exclude={"price_per_m2_pln"})
        data.update(source=("otodom", "morizon", "gratka")[index % 3],
                    source_listing_id=f"case-{index}", **change)
        items.append(type(base).model_validate(data))
    rng = random.Random(8128)
    for index in range(18, 118):
        item = generated_listing(index)
        # Dense neighborhoods exercise ambiguity and complete-link rejection.
        data = item.model_dump(exclude={"price_per_m2_pln"})
        data.update(area_m2=rng.choice([70.1, 70.3, 70.6, 90.0]),
                    rooms=rng.choice([3, 4]), city=rng.choice(["Kraków", "KRAKOW"]),
                    floor=rng.choice([None, 0, 1]), street=rng.choice([None, "Testowa"]),
                    district=rng.choice([None, "Dębniki", "Debniki"]),
                    construction_year=rng.choice([None, 2020, 2021, 2022]))
        items.append(type(item).model_validate(data))
    return items


def run_sequence(path, service_class, items, *, legacy: bool):
    engine = create_database_engine(f"sqlite:///{path}")
    try:
        initialize_database(engine)
        factory = sessionmaker(engine, expire_on_commit=False)
        repository = ListingRepository(factory)
        service = service_class(factory)
        assignments = []
        if legacy:
            for item in items[:20]:
                repository.upsert_seeded_inventory(item, first_seen_at=NOW, last_seen_at=NOW)
        for index, item in enumerate(items):
            repository.upsert_seeded_inventory(
                item, first_seen_at=NOW, last_seen_at=NOW,
                alternate_source_listing_ids=(f"alias-{index}",),
            )
            assignment = service.assign_listing(item.source, f"alias-{index}")
            assignments.append(assignment)
            # Exact repeated identities and existing membership short circuit.
            assignments.append(service.assign_listing(item.source, item.source_listing_id))
        # An updated member can invalidate a cluster. A candidate must match ALL
        # its members, including those eliminated by the coarse lookup.
        changed = items[0].model_copy(update={"rooms": 9})
        repository.upsert_seeded_inventory(changed, first_seen_at=NOW, last_seen_at=NOW)
        for index, preserve in enumerate((True, False), start=200):
            repository.upsert_seeded_inventory(
                items[0], first_seen_at=NOW, last_seen_at=NOW, preserve_existing=preserve,
            )
            new = items[1].model_copy(update={"source_listing_id": f"extra-{index}"})
            repository.upsert_seeded_inventory(new, first_seen_at=NOW, last_seen_at=NOW)
            assignments.append(service.assign_listing(new.source, new.source_listing_id))
        with factory() as session:
            records = session.scalars(select(ListingRecord).order_by(ListingRecord.id)).all()
            origins = [(record.id, record.inventory_origin) for record in records]
        snapshots, memberships = service._load_snapshots_and_memberships()
        possible = find_possible_duplicates(snapshots, cluster_ids_by_listing_id=memberships)
        pairs = [
            (pair.listing_a.database_id, pair.listing_b.database_id, pair.assessment)
            for pair in possible
        ]
        return assignments, stored_result(factory), origins, pairs
    finally:
        engine.dispose()


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("order", ["forward", "reverse", "shuffled"])
def test_assignment_matches_original(tmp_path, legacy, order):
    items = variants()
    if order == "reverse":
        items.reverse()
    elif order == "shuffled":
        random.Random(421).shuffle(items)
    old = run_sequence(tmp_path / "old.db", ReferenceClusterService, items, legacy=legacy)
    new = run_sequence(tmp_path / "new.db", ClusterService, items, legacy=legacy)
    # Cluster IDs, memberships, scores, evidence, flags and review pairs all match.
    assert new == old


def test_candidate_cluster_includes_incompatible_members(tmp_path):
    engine = create_database_engine(f"sqlite:///{tmp_path / 'complete-link.db'}")
    try:
        initialize_database(engine)
        factory = sessionmaker(engine, expire_on_commit=False)
        repository = ListingRepository(factory)
        service = ClusterService(factory)
        first = generated_listing(1)
        second = generated_listing(2, property_id=1)
        for item in (first, second):
            repository.upsert_seeded_inventory(item, first_seen_at=NOW, last_seen_at=NOW)
            service.assign_listing(item.source, item.source_listing_id)
        repository.upsert_seeded_inventory(
            first.model_copy(update={"area_m2": 120.0}),
            first_seen_at=NOW, last_seen_at=NOW + timedelta(days=1),
        )
        third = generated_listing(3, property_id=1)
        repository.upsert_seeded_inventory(third, first_seen_at=NOW, last_seen_at=NOW)
        assignment = service.assign_listing(third.source, third.source_listing_id)
        assert assignment.cross_source_duplicate is False
        assert assignment.cluster_id == 2
    finally:
        engine.dispose()


def test_same_source_possible_pairs_stay_review_only(tmp_path):
    first = generated_listing(1).model_copy(update={
        "description": "Skawina, Testowa\nSynthetic description",
        "title": "Sunny garden residence",
    })
    second = first.model_copy(update={"source_listing_id": "another-identity"})
    snapshots = [ListingSnapshot(1, first, NOW), ListingSnapshot(2, second, NOW)]
    assert len(find_possible_duplicates(snapshots)) == 1
    old = run_sequence(tmp_path / "old.db", ReferenceClusterService, [first, second], legacy=False)
    new = run_sequence(tmp_path / "new.db", ClusterService, [first, second], legacy=False)
    assert new == old
    assert new[0][2].cross_source_duplicate is False


def test_assignment_query_count_does_not_grow_with_clusters(tmp_path):
    from benchmarks.duplicate_clustering import populate

    engine = create_database_engine(f"sqlite:///{tmp_path / 'queries.db'}")
    try:
        initialize_database(engine)
        factory = sessionmaker(engine, expire_on_commit=False)
        populate(factory, 500)
        item = generated_listing(501, property_id=1)
        repository = ListingRepository(factory)
        repository.upsert_seeded_inventory(item, first_seen_at=NOW, last_seen_at=NOW)
        statements = []
        event.listen(engine, "before_cursor_execute",
                     lambda conn, cursor, sql, params, ctx, many: statements.append(sql))
        ClusterService(factory).assign_listing(item.source, item.source_listing_id)
        assert len(statements) <= 8
        with factory() as session:
            evidence = session.scalar(select(PropertyClusterMember.evidence_json).where(
                PropertyClusterMember.listing_id == 501
            ))
        assert json.loads(evidence)["positive"]
    finally:
        engine.dispose()
