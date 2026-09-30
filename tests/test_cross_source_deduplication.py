"""Conservative cross-source duplicate clustering tests."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

from app.config_loader import load_search_profile
from app.database import ListingRepository, create_database_engine, initialize_database
from app.database.models import ListingRecord, PropertyCluster, PropertyClusterMember
from app.deduplication import (
    ClusterService,
    ConfirmedClusterState,
    ListingSnapshot,
    MatchType,
    PossibleDuplicateCandidate,
    audit_confirmed_clusters,
    build_reconciliation_plan,
    compare_listings,
    find_possible_duplicates,
    group_possible_duplicates,
    select_representative,
)
from app.events import ListingEventType, detect_listing_event
from app.filters import FilterDecision, FilterResult
from app.models.property_listing import PropertyType
from app.monitoring.market_benchmark import load_observations
from app.monitoring.service import MonitoringResult
from app.recommendations.service import RecommendationService
from app.sources import MockSourceAdapter
from app.telegram.policy import NotificationPolicy

NOW = datetime(2026, 9, 17, tzinfo=UTC)


def listing(**changes):
    baseline = MockSourceAdapter().fetch_listings()[0]
    data = baseline.model_dump(exclude={"price_per_m2_pln"})
    data.update(
        source="morizon",
        source_listing_id="mzn2048050352",
        title="Nowe mieszkanie Kraków Os. Złocień",
        city="Kraków",
        district="Bieżanów-Prokocim",
        price_pln=859_000,
        area_m2=86.54,
        rooms=5,
        floor=1,
        total_floors=None,
        construction_year=None,
        street=None,
        fetched_at=NOW,
    )
    data.update(changes)
    return type(baseline).model_validate(data)


def counterpart(**changes):
    values = {
        "source": "nieruchomosci_online",
        "source_listing_id": "26976593",
        "title": "Apartament z ogródkiem Kraków",
        "district": None,
        "total_floors": 2,
        "construction_year": 2026,
    }
    values.update(changes)
    return listing(**values)


def repository(tmp_path):
    engine = create_database_engine(f"sqlite:///{tmp_path / 'clusters.db'}")
    initialize_database(engine)
    return engine, ListingRepository(sessionmaker(engine, expire_on_commit=False))


def test_real_style_pair_is_probable_and_explainable() -> None:
    assessment = compare_listings(listing(), counterpart())
    assert assessment.match_type is MatchType.PROBABLE
    assert assessment.auto_cluster is True
    assert assessment.score >= 70
    assert "same floor" in assessment.positive_evidence


def test_price_or_area_alone_never_clusters() -> None:
    same_price = counterpart(city="Skawina", area_m2=120, rooms=3)
    same_area = counterpart(city="Wieliczka", price_pln=700_000, rooms=2)
    assert compare_listings(listing(), same_price).match_type is MatchType.NO_MATCH
    assert compare_listings(listing(), same_area).match_type is MatchType.NO_MATCH


def test_hard_conflicts_prevent_clustering() -> None:
    assert compare_listings(listing(), counterpart(area_m2=90)).match_type is MatchType.NO_MATCH
    assert (
        compare_listings(
            listing(), counterpart(property_type=PropertyType.HOUSE)
        ).match_type
        is MatchType.NO_MATCH
    )
    assert compare_listings(listing(), counterpart(city="Skawina")).match_type is MatchType.NO_MATCH
    assert compare_listings(listing(), counterpart(rooms=4)).match_type is MatchType.NO_MATCH


def test_unknown_fields_are_not_conflicts_and_titles_need_not_match() -> None:
    assessment = compare_listings(
        listing(floor=None, construction_year=None),
        counterpart(floor=None, construction_year=None),
    )
    assert not assessment.conflicts
    assert assessment.match_type is MatchType.POSSIBLE
    assert assessment.auto_cluster is False
    assert "same price" in assessment.positive_evidence


def test_exact_price_is_supporting_evidence_not_an_identity_signal() -> None:
    assessment = compare_listings(
        listing(floor=None, construction_year=None, district=None),
        counterpart(floor=None, construction_year=None, district=None),
    )
    assert assessment.score == 75
    assert "same price" in assessment.positive_evidence
    assert assessment.match_type is MatchType.POSSIBLE
    assert assessment.auto_cluster is False


def test_matching_floor_is_an_independent_identity_signal() -> None:
    assessment = compare_listings(
        listing(floor=1, construction_year=None, district=None),
        counterpart(floor=1, construction_year=None, district=None),
    )
    assert assessment.match_type is MatchType.PROBABLE
    assert assessment.auto_cluster is True
    assert "same floor" in assessment.positive_evidence


def test_matching_district_is_an_independent_identity_signal() -> None:
    assessment = compare_listings(
        listing(floor=None, construction_year=None, district="Złocień"),
        counterpart(floor=None, construction_year=None, district="Złocień"),
    )
    assert assessment.match_type is MatchType.PROBABLE
    assert assessment.auto_cluster is True
    assert "same district" in assessment.positive_evidence


def test_matching_street_is_an_independent_identity_signal() -> None:
    assessment = compare_listings(
        listing(floor=None, construction_year=None, district=None, street="ul. Testowa 1"),
        counterpart(
            floor=None,
            construction_year=None,
            district=None,
            street="Testowa 1",
        ),
    )
    assert assessment.match_type is MatchType.EXACT
    assert assessment.auto_cluster is True
    assert "same street" in assessment.positive_evidence


def test_audited_otodom_pairs_without_identity_signals_do_not_cluster() -> None:
    first = listing(
        source="otodom",
        source_listing_id="ID4D7P6",
        title="4 pokoje Prądnik Biały Promocja",
        area_m2=60.79,
        rooms=4,
        price_pln=842_550,
        floor=None,
        construction_year=None,
        district="Prądnik Biały",
    )
    second = counterpart(
        source_listing_id="26976500",
        title="Mieszkanie z miejscem parkingowym, ul. Piaszczysta",
        area_m2=60.79,
        rooms=4,
        price_pln=842_550,
        floor=None,
        construction_year=None,
        district=None,
    )
    assert compare_listings(first, second).match_type is MatchType.POSSIBLE

    third = first.model_copy(
        update={
            "source_listing_id": "ID4D7Dr",
            "title": "3 pokoje 63,6m2 Balkon",
            "district": "Mistrzejowice",
            "price_pln": 756_483,
            "area_m2": 63.57,
            "rooms": 3,
        }
    )
    fourth = second.model_copy(
        update={
            "source_listing_id": "26975942",
            "title": "Mieszkanie z miejscem parkingowym Kraków",
            "district": None,
            "price_pln": 756_483,
            "area_m2": 63.57,
            "rooms": 3,
        }
    )
    assert compare_listings(third, fourth).match_type is MatchType.POSSIBLE


def test_generic_titles_without_structured_agreement_do_not_cluster() -> None:
    assessment = compare_listings(
        listing(title="Nowe mieszkanie"),
        counterpart(title="Nowe mieszkanie", area_m2=100),
    )
    assert assessment.match_type is MatchType.NO_MATCH


def test_same_source_event_identity_and_price_drop_are_unchanged() -> None:
    original = listing()
    assert detect_listing_event(original, original).event_type is ListingEventType.UNCHANGED
    lower = original.model_copy(update={"price_pln": 849_000})
    assert detect_listing_event(lower, original).event_type is ListingEventType.PRICE_DROP


def test_cluster_assignment_and_no_transitive_overmerge(tmp_path) -> None:
    engine, repo = repository(tmp_path)
    a = listing(source="a", source_listing_id="a", area_m2=80.0)
    b = listing(source="b", source_listing_id="b", area_m2=80.4)
    c = listing(source="c", source_listing_id="c", area_m2=80.8)
    for value in (a, b, c):
        repo.upsert_observation(value, observed_at=NOW)
    service = ClusterService(repo.session_factory)
    service.rebuild(apply=True)
    with repo.session_factory() as session:
        memberships = session.scalars(select(PropertyClusterMember)).all()
        cluster_ids = {item.listing_id: item.cluster_id for item in memberships}
        records = {item.source: item.id for item in session.scalars(select(ListingRecord))}
    assert cluster_ids[records["a"]] == cluster_ids[records["b"]]
    assert cluster_ids[records["c"]] != cluster_ids[records["a"]]
    engine.dispose()


def test_live_assignment_matches_one_legacy_unclustered_record(tmp_path) -> None:
    engine, repo = repository(tmp_path)
    first = listing()
    second = counterpart()
    repo.upsert_observation(first, observed_at=NOW)
    repo.upsert_observation(second, observed_at=NOW)

    assignment = ClusterService(repo.session_factory).assign_listing(
        second.source, second.source_listing_id
    )

    assert assignment.cross_source_duplicate is True
    with repo.session_factory() as session:
        members = session.scalars(
            select(PropertyClusterMember).where(
                PropertyClusterMember.cluster_id == assignment.cluster_id
            )
        ).all()
    assert len(members) == 2
    engine.dispose()


def test_representative_is_complete_then_fresh_then_stable() -> None:
    sparse = ListingSnapshot(1, listing(floor=None, district=None), NOW)
    rich = ListingSnapshot(2, counterpart(has_garden=True), NOW - timedelta(days=1))
    assert select_representative([sparse, rich]) is rich
    tied_old = ListingSnapshot(3, counterpart(), NOW - timedelta(days=1))
    tied_new = ListingSnapshot(4, counterpart(), NOW)
    assert select_representative([tied_old, tied_new]) is tied_new


def test_top_picks_and_benchmark_use_one_cluster_representative(tmp_path) -> None:
    engine, repo = repository(tmp_path)
    for value in (listing(), counterpart(has_garden=True)):
        repo.upsert_observation(value, observed_at=NOW)
    ClusterService(repo.session_factory).rebuild(apply=True)
    service = RecommendationService(repo, load_search_profile("config/search_profile.yaml"))
    assert len(service.candidates(limit=5, min_score=65, now=NOW)) == 1
    assert len(load_observations(repo)) == 1
    engine.dispose()


def test_cross_source_new_is_suppressed_but_price_drop_is_not() -> None:
    current = counterpart()
    filtered = FilterResult(FilterDecision.MATCH, current, [])
    new_result = MonitoringResult(
        current,
        filtered,
        detect_listing_event(current),
        False,
        None,
        cross_source_duplicate=True,
    )
    assert NotificationPolicy().evaluate(new_result).should_notify is False
    previous = current.model_copy(update={"price_pln": 900_000})
    drop_result = MonitoringResult(
        current,
        filtered,
        detect_listing_event(current, previous),
        False,
        None,
        cross_source_duplicate=True,
    )
    assert NotificationPolicy().evaluate(drop_result).should_notify is True


def test_schema_is_additive_and_source_records_remain_independent(tmp_path) -> None:
    engine, repo = repository(tmp_path)
    for value in (listing(), counterpart()):
        repo.upsert_observation(value, observed_at=NOW)
    ClusterService(repo.session_factory).rebuild(apply=True)
    with repo.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(ListingRecord)) == 2
        assert session.scalar(select(func.count()).select_from(PropertyCluster)) == 1
        assert session.scalar(select(func.count()).select_from(PropertyClusterMember)) == 2
    engine.dispose()


def snapshot(database_id, value):
    return ListingSnapshot(database_id, value, NOW)


def same_source_review_pair():
    first = listing(
        source="otodom",
        source_listing_id="unit-a",
        title="Four rooms with garage promotion",
        city="Krakow",
        district=None,
        street=None,
        floor=None,
        construction_year=None,
        description="Pradnik Bialy, Krakow, malopolskie\nListing details",
        area_m2=60.12,
        price_pln=808_300,
        rooms=4,
    )
    second = first.model_copy(update={
        "source_listing_id": "unit-b",
        "area_m2": 60.15,
        "price_pln": 808_450,
    })
    return first, second


def test_same_source_listing_id_remains_exact() -> None:
    first, _ = same_source_review_pair()
    changed_price = first.model_copy(update={"price_pln": 810_000})
    assessment = compare_listings(first, changed_price)
    assert assessment.match_type is MatchType.EXACT
    assert assessment.auto_cluster


def test_same_source_similar_units_are_review_only_and_not_suppressed(tmp_path) -> None:
    first, second = same_source_review_pair()
    assessment = compare_listings(first, second)
    assert assessment.match_type is MatchType.POSSIBLE
    assert assessment.score >= 75
    assert not assessment.auto_cluster
    snapshots = [snapshot(1, first), snapshot(2, second)]
    assert len(find_possible_duplicates(snapshots)) == 1
    assert [len(group) for group in group_possible_duplicates(snapshots)] == [1, 1]
    engine, repo = repository(tmp_path)
    repo.upsert_observation(first, observed_at=NOW)
    repo.upsert_observation(second, observed_at=NOW)
    groups = ClusterService(repo.session_factory).rebuild(apply=True)
    assert [len(group) for group in groups] == [1, 1]
    engine.dispose()


def test_same_development_different_floor_or_outdoor_facts_do_not_merge() -> None:
    first, second = same_source_review_pair()
    different_floor = second.model_copy(update={"floor": 2})
    first_floor = first.model_copy(update={"floor": 1})
    assert compare_listings(first_floor, different_floor).match_type is MatchType.NO_MATCH
    different_garden = second.model_copy(update={"has_garden": False})
    with_garden = first.model_copy(update={"has_garden": True})
    assert compare_listings(with_garden, different_garden).match_type is MatchType.NO_MATCH


def test_close_price_and_area_without_title_or_location_is_not_same_source_evidence() -> None:
    first, second = same_source_review_pair()
    different_title = second.model_copy(update={"title": "Other project"})
    missing_location = second.model_copy(update={"description": "No location"})
    assert compare_listings(first, different_title).match_type is MatchType.NO_MATCH
    assert compare_listings(first, missing_location).match_type is MatchType.NO_MATCH


def test_possible_candidate_discovery_is_cross_source_and_deduplicated() -> None:
    first = listing(floor=None, construction_year=None, district=None)
    second = counterpart(floor=None, construction_year=None, district=None)
    candidates = find_possible_duplicates([snapshot(1, first), snapshot(2, second)])
    assert len(candidates) == 1
    candidate = candidates[0]
    assert isinstance(candidate, PossibleDuplicateCandidate)
    assert candidate.assessment.match_type is MatchType.POSSIBLE
    assert (candidate.listing_a.database_id, candidate.listing_b.database_id) == (1, 2)


def test_possible_discovery_excludes_same_source_no_match_and_auto_clusterable() -> None:
    first = listing(floor=None, construction_year=None, district=None)
    same_source = first.model_copy(update={"source_listing_id": "other"})
    conflict = counterpart(city="Skawina", floor=None, construction_year=None)
    candidates = find_possible_duplicates(
        [
            snapshot(1, first),
            snapshot(2, same_source),
            snapshot(3, conflict),
        ]
    )
    assert candidates == []
    probable = counterpart(floor=1)
    assert find_possible_duplicates(
        [snapshot(1, listing(floor=1)), snapshot(2, probable)]
    ) == []


def test_possible_discovery_excludes_same_confirmed_cluster_but_not_different_ones() -> None:
    first = listing(floor=None, construction_year=None, district=None)
    second = counterpart(floor=None, construction_year=None, district=None)
    snapshots = [snapshot(1, first), snapshot(2, second)]
    assert find_possible_duplicates(snapshots, cluster_ids_by_listing_id={1: 7, 2: 7}) == []
    candidates = find_possible_duplicates(
        snapshots, cluster_ids_by_listing_id={1: 7, 2: 8}
    )
    assert len(candidates) == 1
    assert candidates[0].listing_a_cluster_id == 7
    assert candidates[0].listing_b_cluster_id == 8


def test_possible_discovery_orders_by_score_and_filters_listing_and_minimum() -> None:
    high_a = listing(
        source="high_a", floor=None, construction_year=None, district=None
    )
    high_b = counterpart(
        source="high_b", floor=None, construction_year=None, district=None
    )
    low_a = listing(
        source="low_a",
        city="Wieliczka",
        floor=None,
        construction_year=None,
        district=None,
    )
    low_b = counterpart(
        source="low_b",
        city="Wieliczka",
        price_pln=850_410,
        floor=None,
        construction_year=None,
        district=None,
    )
    candidates = find_possible_duplicates(
        [
            snapshot(1, high_a),
            snapshot(2, high_b),
            snapshot(3, low_a),
            snapshot(4, low_b),
        ]
    )
    assert [item.assessment.score for item in candidates] == [75, 71]
    scoped = find_possible_duplicates(
        [snapshot(1, high_a), snapshot(2, high_b), snapshot(3, low_a), snapshot(4, low_b)],
        listing_ids={1},
    )
    assert [(item.listing_a.database_id, item.listing_b.database_id) for item in scoped] == [(1, 2)]
    assert len(find_possible_duplicates(
        [snapshot(1, high_a), snapshot(2, high_b)], listing_id=1
    )) == 1
    assert not find_possible_duplicates(
        [snapshot(1, high_a), snapshot(2, high_b)], min_score=76
    )


def test_confirmed_cluster_audit_marks_possible_pair_stale() -> None:
    members = [
        snapshot(1, listing(floor=None, construction_year=None, district=None)),
        snapshot(2, counterpart(floor=None, construction_year=None, district=None)),
    ]
    audit = audit_confirmed_clusters(members, {1: 9, 2: 9})[0]
    assert audit.state is ConfirmedClusterState.STALE
    assert audit.pairwise_assessments[0][2].match_type is MatchType.POSSIBLE


def test_confirmed_cluster_audit_marks_current_pair_valid() -> None:
    members = [snapshot(1, listing()), snapshot(2, counterpart())]
    audit = audit_confirmed_clusters(members, {1: 9, 2: 9})[0]
    assert audit.state is ConfirmedClusterState.VALID


def test_reconciliation_plan_is_read_only_and_replaces_stale_group() -> None:
    members = [
        snapshot(1, listing(floor=None, construction_year=None, district=None)),
        snapshot(2, counterpart(floor=None, construction_year=None, district=None)),
    ]
    plan = build_reconciliation_plan(members, {1: 9, 2: 9})
    assert plan.cluster_ids_to_delete == (9,)
    assert plan.groups_to_create == ((1,), (2,))
    assert plan.membership_removals == 2


def test_apply_reconciliation_removes_stale_memberships_idempotently(tmp_path) -> None:
    engine, repo = repository(tmp_path)
    first = listing(floor=None, construction_year=None, district=None)
    second = counterpart(floor=None, construction_year=None, district=None)
    repo.upsert_observation(first, observed_at=NOW)
    repo.upsert_observation(second, observed_at=NOW)
    service = ClusterService(repo.session_factory)
    with repo.session_factory.begin() as session:
        records = session.scalars(select(ListingRecord).order_by(ListingRecord.id)).all()
        cluster = PropertyCluster(created_at=NOW, updated_at=NOW)
        session.add(cluster)
        session.flush()
        for record in records:
            service._add_member(
                session,
                cluster.id,
                record.id,
                compare_listings(first, second),
            )
    plan = service.reconciliation_plan()
    service.apply_reconciliation(plan)
    with repo.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(ListingRecord)) == 2
        assert session.scalar(select(func.count()).select_from(PropertyClusterMember)) == 2
        assert session.scalar(select(func.count()).select_from(PropertyCluster)) == 2
    second_plan = service.reconciliation_plan()
    assert second_plan.cluster_ids_to_delete == ()
    assert second_plan.groups_to_create == ()
    engine.dispose()
