"""Tests for SQLite initialization, conversion, and listing persistence."""

from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, func, inspect, select
from sqlalchemy.orm import Session, sessionmaker

from app.database import ListingRepository, create_database_engine, initialize_database
from app.database.models import ListingRecord
from app.events import ListingEventType
from app.models.property_listing import PropertyListing
from app.sources import MockSourceAdapter


@pytest.fixture
def database(
    tmp_path: Path,
) -> Iterator[tuple[Engine, sessionmaker[Session], ListingRepository]]:
    engine = create_database_engine(f"sqlite:///{tmp_path / 'test.db'}")
    initialize_database(engine)
    factory = sessionmaker(engine, expire_on_commit=False)
    yield engine, factory, ListingRepository(factory)
    engine.dispose()


@pytest.fixture
def listing_factory() -> Callable[..., PropertyListing]:
    baseline = MockSourceAdapter().fetch_listings()[0]

    def create(**changes: Any) -> PropertyListing:
        data = baseline.model_dump(exclude={"price_per_m2_pln"})
        data.update(changes)
        return PropertyListing.model_validate(data)

    return create


def test_database_initialization_creates_required_tables(
    database: tuple[Engine, sessionmaker[Session], ListingRepository],
) -> None:
    engine, _, _ = database

    assert set(inspect(engine).get_table_names()) == {
        "backfill_receipts",
        "buyer_property_followups",
        "buyer_decisions",
        "shared_buyer_migration",
        "buyer_viewing_evaluations",
        "buyer_property_notes",
        "listing_identity_aliases",
        "listings",
        "manual_listing_enrichments",
        "notification_outbox",
        "price_history",
        "property_cluster_members",
        "property_clusters",
        "recommendations",
        "telegram_control_state",
    }


def test_save_and_retrieve_listing(
    database: tuple[Engine, sessionmaker[Session], ListingRepository],
    listing_factory: Callable[..., PropertyListing],
) -> None:
    _, _, repository = database
    listing = listing_factory()

    event = repository.save_new_listing(listing)

    assert event.event_type is ListingEventType.NEW
    assert repository.get_listing(listing.source, listing.source_listing_id) == listing


def test_upsert_duplicate_identity_does_not_duplicate_row(
    database: tuple[Engine, sessionmaker[Session], ListingRepository],
    listing_factory: Callable[..., PropertyListing],
) -> None:
    _, factory, repository = database
    listing = listing_factory()

    repository.upsert_observation(listing)
    event = repository.upsert_observation(listing)

    with factory() as session:
        count = session.scalar(select(func.count()).select_from(ListingRecord))
    assert count == 1
    assert event.event_type is ListingEventType.UNCHANGED
    assert repository.get_price_history(listing.source, listing.source_listing_id) == []


def test_price_changes_create_ordered_history_and_update_current_record(
    database: tuple[Engine, sessionmaker[Session], ListingRepository],
    listing_factory: Callable[..., PropertyListing],
) -> None:
    _, _, repository = database
    first_time = datetime(2026, 1, 1, tzinfo=UTC)
    drop_time = first_time + timedelta(hours=1)
    increase_time = first_time + timedelta(hours=2)
    original = listing_factory(price_pln=900_000)
    lower = listing_factory(price_pln=850_000, title="Updated after drop")
    higher = listing_factory(price_pln=925_000, title="Updated after increase")

    first_event = repository.upsert_observation(original, observed_at=first_time)
    drop_event = repository.upsert_observation(lower, observed_at=drop_time)
    increase_event = repository.upsert_observation(higher, observed_at=increase_time)
    history = repository.get_price_history(original.source, original.source_listing_id)
    stored = repository.get_listing(original.source, original.source_listing_id)
    timestamps = repository.get_seen_timestamps(original.source, original.source_listing_id)

    assert first_event.event_type is ListingEventType.NEW
    assert drop_event.event_type is ListingEventType.PRICE_DROP
    assert increase_event.event_type is ListingEventType.PRICE_INCREASE
    assert [(row.previous_price_pln, row.new_price_pln) for row in history] == [
        (900_000, 850_000),
        (850_000, 925_000),
    ]
    assert [row.changed_at for row in history] == [drop_time, increase_time]
    assert stored is not None
    assert stored.price_pln == 925_000
    assert stored.title == "Updated after increase"
    assert timestamps == (first_time, increase_time)


def test_unchanged_observation_updates_last_seen_but_preserves_first_seen(
    database: tuple[Engine, sessionmaker[Session], ListingRepository],
    listing_factory: Callable[..., PropertyListing],
) -> None:
    _, _, repository = database
    first_time = datetime(2026, 2, 1, tzinfo=UTC)
    second_time = first_time + timedelta(days=1)
    listing = listing_factory()

    repository.upsert_observation(listing, observed_at=first_time)
    event = repository.upsert_observation(
        listing_factory(title="New metadata"), observed_at=second_time
    )

    stored = repository.get_listing(listing.source, listing.source_listing_id)
    assert event.event_type is ListingEventType.UNCHANGED
    assert repository.get_seen_timestamps(listing.source, listing.source_listing_id) == (
        first_time,
        second_time,
    )
    assert repository.get_price_history(listing.source, listing.source_listing_id) == []
    assert stored is not None and stored.title == "New metadata"


def test_stale_observation_cannot_overwrite_newer_inventory_or_add_history(
    database: tuple[Engine, sessionmaker[Session], ListingRepository],
    listing_factory: Callable[..., PropertyListing],
) -> None:
    _, _, repository = database
    newer_time = datetime(2026, 2, 2, tzinfo=UTC)
    older_time = newer_time - timedelta(days=1)
    current = listing_factory(price_pln=800_000, title="Current snapshot")
    stale = listing_factory(price_pln=850_000, title="Stale snapshot")
    repository.upsert_observation(current, observed_at=newer_time)

    event = repository.upsert_observation(stale, observed_at=older_time)

    stored = repository.get_listing(current.source, current.source_listing_id)
    assert event.event_type is ListingEventType.UNCHANGED
    assert stored is not None
    assert (stored.price_pln, stored.title) == (800_000, "Current snapshot")
    assert repository.get_price_history(current.source, current.source_listing_id) == []


def test_optional_fields_round_trip_through_property_listing_conversion(
    database: tuple[Engine, sessionmaker[Session], ListingRepository],
    listing_factory: Callable[..., PropertyListing],
) -> None:
    _, _, repository = database
    published_at = datetime(2025, 12, 20, 8, 30, tzinfo=UTC)
    listing = listing_factory(
        neighbourhood="Ruczaj",
        street="Kobierzyńska",
        latitude=50.0301,
        longitude=19.9123,
        condition="fully_renovated",
        floor=2,
        total_floors=5,
        parking_description="Underground space",
        garden_area_m2=25.5,
        has_balcony=True,
        has_terrace=False,
        description="Quiet apartment",
        seller_type="private",
        published_at=published_at,
    )

    repository.upsert_observation(listing)
    reconstructed = repository.get_listing(listing.source, listing.source_listing_id)

    assert reconstructed == listing
    assert reconstructed is not listing


def test_same_source_id_is_isolated_between_sources(
    database: tuple[Engine, sessionmaker[Session], ListingRepository],
    listing_factory: Callable[..., PropertyListing],
) -> None:
    _, factory, repository = database
    first = listing_factory(source="source-a", source_listing_id="shared-id")
    second = listing_factory(source="source-b", source_listing_id="shared-id")

    repository.upsert_observation(first)
    repository.upsert_observation(second)

    with factory() as session:
        count = session.scalar(select(func.count()).select_from(ListingRecord))
    assert count == 2
    assert repository.get_listing("source-a", "shared-id") == first
    assert repository.get_listing("source-b", "shared-id") == second


def test_file_database_state_survives_new_engine_and_repository(
    tmp_path: Path, listing_factory: Callable[..., PropertyListing]
) -> None:
    database_url = f"sqlite:///{tmp_path / 'persistent.db'}"
    first_engine = create_database_engine(database_url)
    initialize_database(first_engine)
    first_repository = ListingRepository(sessionmaker(first_engine, expire_on_commit=False))
    listing = listing_factory()
    first_repository.upsert_observation(listing)
    first_engine.dispose()

    second_engine = create_database_engine(database_url)
    second_repository = ListingRepository(sessionmaker(second_engine, expire_on_commit=False))
    event = second_repository.upsert_observation(listing)

    assert event.event_type is ListingEventType.UNCHANGED
    second_engine.dispose()
