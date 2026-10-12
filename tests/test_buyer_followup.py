"""Persistent buyer follow-up is local, explicit, and separate from scoring."""

from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

from app.database import ListingRepository, create_database_engine, initialize_database
from app.database.models import (
    BuyerPropertyFollowup,
    ListingRecord,
    NotificationOutboxRecord,
    PropertyCluster,
    PropertyClusterMember,
)
from app.deduplication import MatchType, compare_listings
from app.recommendations.buyer_comparison import select_buyer_shortlist
from app.recommendations.followup import BuyerFollowupService, FollowupStatus
from app.scoring import RecommendationClass
from app.sources import MockSourceAdapter
from tests.test_buyer_comparison import candidate


def make_service(tmp_path: Path):
    engine = create_database_engine(f"sqlite:///{tmp_path / 'followup.db'}")
    initialize_database(engine)
    factory = sessionmaker(engine, expire_on_commit=False)
    return engine, factory, ListingRepository(factory), BuyerFollowupService(factory)


def seed(repository, *, source_listing_id="one", source="mock") -> int:
    listing = (
        MockSourceAdapter()
        .fetch_listings()[0]
        .model_copy(update={"source": source, "source_listing_id": source_listing_id})
    )
    repository.upsert_observation(listing)
    with repository.session_factory() as session:
        return session.scalar(select(func.max(ListingRecord.id)))


def test_default_new_is_read_only_and_status_creates_followup(tmp_path: Path) -> None:
    engine, factory, repository, service = make_service(tmp_path)
    listing_id = seed(repository)

    assert service.get(listing_id).status is FollowupStatus.NEW
    with factory() as session:
        assert session.scalar(select(func.count()).select_from(BuyerPropertyFollowup)) == 0

    changed = service.set_status(listing_id, FollowupStatus.CONTACTED)

    assert changed.status is FollowupStatus.CONTACTED
    assert changed.contacted_at is not None
    with factory() as session:
        assert session.scalar(select(func.count()).select_from(BuyerPropertyFollowup)) == 1
        assert session.scalar(select(func.count()).select_from(NotificationOutboxRecord)) == 0
    engine.dispose()


def test_notes_append_exactly_and_viewing_datetime_persists(tmp_path: Path) -> None:
    engine, _, repository, service = make_service(tmp_path)
    listing_id = seed(repository)
    service.add_note(listing_id, "Parking included in price.")
    service.add_note(listing_id, "Viewing booked Saturday 12:00.")
    booked = service.book_viewing(listing_id, datetime(2026, 9, 21, 18, 30, tzinfo=UTC))

    assert booked.status is FollowupStatus.VIEWING_BOOKED
    assert booked.viewing_at == datetime(2026, 9, 21, 18, 30, tzinfo=UTC)
    assert booked.notes == ("Parking included in price.", "Viewing booked Saturday 12:00.")
    engine.dispose()


@pytest.mark.parametrize("status", [FollowupStatus.CONTACTED, FollowupStatus.VIEWED])
def test_repeating_household_state_preserves_timestamps(tmp_path: Path, status) -> None:
    engine, _, repository, service = make_service(tmp_path)
    listing_id = seed(repository)
    now = datetime(2026, 10, 12, 12, tzinfo=UTC)
    original = service.set_status(listing_id, status, now=now)
    assert service.set_status(listing_id, status, now=now + timedelta(days=1)) == original
    engine.dispose()


def test_repeated_appointment_is_unchanged_but_new_time_reschedules(tmp_path: Path) -> None:
    engine, _, repository, service = make_service(tmp_path)
    listing_id = seed(repository)
    now = datetime(2026, 10, 12, 12, tzinfo=UTC)
    appointment = now + timedelta(days=1)
    original = service.book_viewing(listing_id, appointment, now=now)
    same_local_time = appointment.astimezone(timezone(timedelta(hours=2)))
    repeated = service.book_viewing(listing_id, same_local_time, now=now + timedelta(hours=1))
    assert repeated == original
    changed = service.book_viewing(
        listing_id, appointment + timedelta(hours=1), now=now + timedelta(hours=2),
    )
    assert changed.viewing_at == appointment + timedelta(hours=1)
    assert changed.updated_at == now + timedelta(hours=2)
    assert changed.id == original.id
    engine.dispose()


def test_rejected_reopening_requires_explicit_force(tmp_path: Path) -> None:
    engine, _, repository, service = make_service(tmp_path)
    listing_id = seed(repository)
    service.set_status(listing_id, FollowupStatus.REJECTED)

    with pytest.raises(ValueError, match="Use --force"):
        service.set_status(listing_id, FollowupStatus.NEEDS_INFO)
    assert (
        service.set_status(listing_id, FollowupStatus.NEEDS_INFO, force=True).status
        is FollowupStatus.NEEDS_INFO
    )
    engine.dispose()


def test_confirmed_cluster_shares_one_physical_followup_but_unclustered_stays_independent(
    tmp_path: Path,
) -> None:
    engine, factory, repository, service = make_service(tmp_path)
    first = seed(repository, source_listing_id="a", source="source-a")
    second = seed(repository, source_listing_id="b", source="source-b")
    third = seed(repository, source_listing_id="c", source="source-c")
    now = datetime.now(UTC)
    with factory.begin() as session:
        cluster = PropertyCluster(created_at=now, updated_at=now)
        session.add(cluster)
        session.flush()
        for listing_id in (first, second):
            session.add(
                PropertyClusterMember(
                    cluster_id=cluster.id,
                    listing_id=listing_id,
                    match_type=MatchType.PROBABLE.value,
                    match_score=80,
                    evidence_json='{"positive": [], "conflicts": []}',
                    created_at=now,
                )
            )

    service.set_status(first, FollowupStatus.REJECTED)

    assert service.get(second).status is FollowupStatus.REJECTED
    assert service.get(third).status is FollowupStatus.NEW
    with factory() as session:
        assert session.scalar(select(func.count()).select_from(BuyerPropertyFollowup)) == 1
    engine.dispose()


def test_same_source_possible_duplicates_keep_independent_followups(tmp_path: Path) -> None:
    engine, factory, repository, service = make_service(tmp_path)
    first = MockSourceAdapter().fetch_listings()[0].model_copy(update={
        "source": "otodom",
        "source_listing_id": "unit-a",
        "title": "Four rooms with garage promotion",
        "city": "Krakow",
        "district": None,
        "street": None,
        "floor": None,
        "construction_year": None,
        "description": "Pradnik Bialy, Krakow, malopolskie\nListing details",
        "area_m2": 60.12,
        "price_pln": 808_300,
        "rooms": 4,
    })
    second = first.model_copy(update={
        "source_listing_id": "unit-b",
        "area_m2": 60.15,
        "price_pln": 808_450,
    })
    assert compare_listings(first, second).match_type is MatchType.POSSIBLE
    repository.upsert_observation(first)
    repository.upsert_observation(second)
    with factory() as session:
        ids = session.scalars(select(ListingRecord.id).order_by(ListingRecord.id)).all()
    service.set_status(ids[0], FollowupStatus.FAVORITE)
    assert service.get(ids[0]).status is FollowupStatus.FAVORITE
    assert service.get(ids[1]).status is FollowupStatus.NEW
    engine.dispose()


def test_shortlist_hides_rejected_and_keeps_manual_priority_without_scoring_change() -> None:
    strong = candidate(1)
    worth = candidate(2, RecommendationClass.WORTH_REVIEWING)
    rejected = type("State", (), {"status": FollowupStatus.REJECTED, "latest_note": None})()
    favorite = type(
        "State", (), {"status": FollowupStatus.FAVORITE, "latest_note": "Great light."}
    )()

    entries = select_buyer_shortlist(
        [strong, worth], limit=10, followups_by_listing_id={1: rejected, 2: favorite}
    )
    assert [entry.candidate.database_id for entry in entries] == [2]
    restored = select_buyer_shortlist(
        [strong, worth],
        limit=10,
        followups_by_listing_id={1: rejected, 2: favorite},
        include_rejected=True,
    )
    assert [entry.candidate.database_id for entry in restored] == [2, 1]


def test_invalid_listing_id_is_clean(tmp_path: Path) -> None:
    engine, _, _, service = make_service(tmp_path)
    with pytest.raises(LookupError, match="not found"):
        service.set_status(999, FollowupStatus.CONTACTED)
    engine.dispose()
