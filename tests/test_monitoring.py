"""Tests for ingestion, filtering, persistence, and event orchestration."""

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import sessionmaker

from app.config_loader import load_search_profile
from app.database import ListingRepository, create_database_engine, initialize_database
from app.events import ListingEventType
from app.filters import FilterDecision, HardFilterEngine
from app.models.property_listing import PropertyListing
from app.monitoring import monitor_provider
from app.sources import MockSourceAdapter

PROJECT_ROOT = Path(__file__).resolve().parents[1]


@dataclass
class StubProvider:
    listings: list[PropertyListing]
    provider_name: str = "monitoring-test"

    def fetch_listings(self) -> list[PropertyListing]:
        return self.listings


@pytest.fixture
def monitoring_components(
    tmp_path: Path,
) -> tuple[Engine, HardFilterEngine, ListingRepository]:
    engine = create_database_engine(f"sqlite:///{tmp_path / 'monitoring.db'}")
    initialize_database(engine)
    repository = ListingRepository(sessionmaker(engine, expire_on_commit=False))
    profile = load_search_profile(PROJECT_ROOT / "config" / "search_profile.yaml")
    return engine, HardFilterEngine(profile), repository


def changed_listing(listing: PropertyListing, **changes: object) -> PropertyListing:
    data = listing.model_dump(exclude={"price_per_m2_pln"})
    data.update(changes)
    return PropertyListing.model_validate(data)


def test_match_and_review_persist_while_reject_is_skipped(
    monitoring_components: tuple[Engine, HardFilterEngine, ListingRepository],
) -> None:
    engine, filter_engine, repository = monitoring_components
    match = MockSourceAdapter().fetch_listings()[0]
    review = changed_listing(match, source_listing_id="review", has_parking=None)
    reject = changed_listing(match, source_listing_id="reject", area_m2=59.9)

    results = monitor_provider(
        StubProvider([match, review, reject]), filter_engine, repository
    )

    assert [result.filter_result.decision for result in results] == [
        FilterDecision.MATCH,
        FilterDecision.REVIEW,
        FilterDecision.REJECT,
    ]
    assert results[0].listing_event is not None
    assert results[0].listing_event.event_type is ListingEventType.NEW
    assert results[1].listing_event is not None
    assert results[1].listing_event.event_type is ListingEventType.NEW
    assert results[2].listing_event is None
    assert results[2].persistence_skipped is True
    assert results[2].persistence_skip_reason == "Listing was rejected by hard filters."
    assert repository.get_listing(match.source, match.source_listing_id) is not None
    assert repository.get_listing(review.source, review.source_listing_id) is not None
    assert repository.get_listing(reject.source, reject.source_listing_id) is None
    engine.dispose()


def test_repeated_monitoring_detects_unchanged_then_price_drop(
    monitoring_components: tuple[Engine, HardFilterEngine, ListingRepository],
) -> None:
    engine, filter_engine, repository = monitoring_components
    listing = MockSourceAdapter().fetch_listings()[0]
    observed_at = datetime(2026, 3, 1, tzinfo=UTC)

    first = monitor_provider(
        StubProvider([listing]), filter_engine, repository, observed_at=observed_at
    )[0]
    unchanged = monitor_provider(
        StubProvider([listing]), filter_engine, repository, observed_at=observed_at
    )[0]
    lower = changed_listing(listing, price_pln=850_000)
    dropped = monitor_provider(
        StubProvider([lower]), filter_engine, repository, observed_at=observed_at
    )[0]

    assert first.listing_event is not None
    assert first.listing_event.event_type is ListingEventType.NEW
    assert unchanged.listing_event is not None
    assert unchanged.listing_event.event_type is ListingEventType.UNCHANGED
    assert dropped.listing_event is not None
    assert dropped.listing_event.event_type is ListingEventType.PRICE_DROP
    assert len(repository.get_price_history(listing.source, listing.source_listing_id)) == 1
    engine.dispose()


def test_alias_observation_assigns_canonical_cluster_without_lookup_error(
    monitoring_components: tuple[Engine, HardFilterEngine, ListingRepository],
) -> None:
    engine, filter_engine, repository = monitoring_components
    canonical = changed_listing(
        MockSourceAdapter().fetch_listings()[0],
        source="otodom",
        source_listing_id="ID4D3Qd",
        title="Nowoczesny dom energooszczÄ™dny | Gotowy do odbioru",
        city="Jawornik",
        district=None,
        property_type="house",
        price_pln=875_000,
        area_m2=130.5,
        rooms=5,
        has_parking=None,
    )
    repository.upsert_seeded_inventory(
        canonical,
        first_seen_at=datetime(2026, 9, 1, tzinfo=UTC),
        last_seen_at=datetime(2026, 9, 18, tzinfo=UTC),
        alternate_source_listing_ids=("fallback-eedeacf1b081007580d035a5",),
    )
    alias = changed_listing(
        canonical, source_listing_id="fallback-eedeacf1b081007580d035a5"
    )

    result = monitor_provider(StubProvider([alias]), filter_engine, repository)[0]

    assert result.listing_event is not None
    assert result.listing_event.event_type is ListingEventType.UNCHANGED
    engine.dispose()
