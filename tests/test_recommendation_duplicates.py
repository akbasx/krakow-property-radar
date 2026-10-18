"""Current-evidence presentation deduplication, independent of stored identity."""

from dataclasses import replace
from datetime import timedelta

import pytest

from app.deduplication import ListingSnapshot, group_recommendation_duplicates
from app.deduplication.cross_source import recommendation_duplicate
from app.recommendations.service import RecommendationService
from tests.test_cross_source_deduplication import NOW, counterpart, listing


def cross_posts():
    first = listing(street="ul. Testowa", floor=1, construction_year=None)
    second = counterpart(street="Testowa", floor=1, construction_year=1990)
    return first, second


def test_current_cross_posts_group_without_stored_membership():
    first, second = cross_posts()
    assert recommendation_duplicate(first, second)
    groups = group_recommendation_duplicates([
        ListingSnapshot(1, first, NOW), ListingSnapshot(2, second, NOW)
    ])
    assert [[item.database_id for item in group] for group in groups] == [[1, 2]]


@pytest.mark.parametrize("changes", [
    {"price_pln": 858_999}, {"area_m2": 86.55}, {"floor": 2},
    {"street": "Other"}, {"street": None}, {"transaction_type": "rent"},
    {"has_parking": False}, {"construction_year": 2000},
])
def test_cross_post_conflicts_and_close_numbers_remain_separate(changes):
    first, second = cross_posts()
    first = first.model_copy(update={"has_parking": True, "construction_year": 1990})
    assert not recommendation_duplicate(first, second.model_copy(update=changes))


def resale_pair():
    first = listing(
        title="Mieszkanie z parkingiem Osiedle Testowe", floor=3, total_floors=4,
        construction_year=1990, description="Kraków, małopolskie", market_type="secondary",
    )
    return first, first.model_copy(update={"source_listing_id": "reposted"})


def test_same_source_old_resale_with_identical_details_is_presentation_only():
    first, second = resale_pair()
    assert recommendation_duplicate(first, second)
    from app.deduplication import compare_listings

    assert not compare_listings(first, second).auto_cluster


@pytest.mark.parametrize("changes", [
    {"price_pln": 858_999}, {"area_m2": 86.55}, {"floor": None},
    {"total_floors": None}, {"construction_year": None},
    {"description": "Skotniki, Kraków, małopolskie"}, {"title": "Other property"},
    {"description": "Kraków, małopolskie\nA different apartment in the same building"},
    {"market_type": "primary"},
])
def test_same_source_uncertain_resale_remains_separate(changes):
    first, second = resale_pair()
    assert not recommendation_duplicate(first, second.model_copy(update=changes))


def test_identical_new_build_units_remain_separate():
    first, second = resale_pair()
    first = first.model_copy(update={"construction_year": NOW.year})
    second = second.model_copy(update={"construction_year": NOW.year})
    assert not recommendation_duplicate(first, second)


def test_602_657_style_distinct_locations_and_titles_remain_separate():
    first = listing(
        title="Loftowe mieszkanie 2 piętra 5 pokoi miejsce postojowe w cenie",
        price_pln=679000, area_m2=79.58, rooms=5, floor=None,
        description="Skotniki, Dębniki, Kraków, małopolskie",
    )
    second = first.model_copy(update={
        "source_listing_id": "other",
        "title": "Loftowe mieszkanie 5 pokoi miejsce postojowe w cenie",
        "description": "Tyniec, Dębniki, Kraków, małopolskie",
    })
    assert not recommendation_duplicate(first, second)


def test_complete_link_prevents_bridge_between_same_source_units():
    first, bridge = cross_posts()
    third = first.model_copy(update={"source_listing_id": "another-unit"})
    groups = group_recommendation_duplicates([
        ListingSnapshot(1, first, NOW), ListingSnapshot(2, bridge, NOW),
        ListingSnapshot(3, third, NOW),
    ])
    assert [len(group) for group in groups] == [2, 1]


def test_richer_representation_keeps_own_position_and_alternate_ids():
    first, second = cross_posts()
    # Minimal dataclass is enough for this presentation-only operation.
    from dataclasses import dataclass

    @dataclass(frozen=True)
    class Candidate:
        database_id: int
        listing: object
        last_seen: object = NOW
        possible_duplicate_ids: tuple = ()

    sparse = Candidate(1, first)
    rich = Candidate(2, second, NOW - timedelta(days=1))
    distinct = Candidate(3, first.model_copy(update={"area_m2": 90}))
    result = RecommendationService._suppress_near_duplicates([sparse, distinct, rich], 2)
    assert result == [distinct, replace(rich, possible_duplicate_ids=(1,))]


def test_enriched_cross_posts_in_separate_clusters_reduce_without_database_writes(tmp_path):
    from sqlalchemy import select

    from app.config_loader import load_search_profile
    from app.database.models import ListingRecord, PropertyClusterMember
    from app.deduplication import ClusterService
    from tests.test_cross_source_deduplication import repository

    engine, repo = repository(tmp_path)
    cluster_service = ClusterService(repo.session_factory)
    sparse = listing(floor=None, district=None, construction_year=None)
    rich = counterpart(floor=None, district=None, construction_year=None)
    third = sparse.model_copy(update={"source": "third"})
    for value in (sparse, rich, third):
        repo.upsert_observation(value, observed_at=NOW)
        cluster_service.assign_listing(value.source, value.source_listing_id)
    for value in (sparse, rich, third):
        updates = {"street": "ul. Testowa", "floor": 1}
        if value.source == rich.source:
            updates["construction_year"] = 1990
        repo.upsert_observation(value.model_copy(update=updates), observed_at=NOW)
    with repo.session_factory() as session:
        before = session.execute(select(
            PropertyClusterMember.listing_id, PropertyClusterMember.cluster_id
        )).all()
        rich_id = session.scalar(
            select(ListingRecord.id).where(ListingRecord.source == rich.source)
        )
    assert len({cluster for _, cluster in before}) == 3
    service = RecommendationService(repo, load_search_profile("config/search_profile.yaml"))
    ranked = service.buyer_ranking_candidates(limit=100, now=NOW)
    assert [candidate.database_id for candidate in ranked] == [rich_id]
    assert len(ranked[0].possible_duplicate_ids) == 2
    with repo.session_factory() as session:
        assert session.execute(select(
            PropertyClusterMember.listing_id, PropertyClusterMember.cluster_id
        )).all() == before
    assert len(repo.list_listings()) == 3
    engine.dispose()
