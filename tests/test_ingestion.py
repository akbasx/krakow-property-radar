"""Tests for fixture ingestion and filtering orchestration."""

from dataclasses import dataclass
from pathlib import Path

from app.config_loader import load_search_profile
from app.filters import FilterDecision, HardFilterEngine
from app.ingestion import FixtureIngestionProvider, ingest_and_filter
from app.models.property_listing import PropertyListing

PROJECT_ROOT = Path(__file__).resolve().parents[1]


@dataclass
class StubIngestionProvider:
    listings: list[PropertyListing]
    provider_name: str = "test-stub"

    def fetch_listings(self) -> list[PropertyListing]:
        return self.listings


def test_fixture_ingestion_returns_normalized_listings() -> None:
    listings = FixtureIngestionProvider().fetch_listings()

    assert len(listings) == 4
    assert all(isinstance(listing, PropertyListing) for listing in listings)


def test_fixture_ingestion_is_deterministic() -> None:
    provider = FixtureIngestionProvider()

    assert provider.fetch_listings() == provider.fetch_listings()


def test_fixture_contains_explicit_price_history() -> None:
    listings = FixtureIngestionProvider().fetch_listings()
    history = [
        listing.price_pln
        for listing in listings
        if listing.source_listing_id == "fixture-price-history"
    ]

    assert history == [900_000, 850_000, 950_000]


def test_orchestration_preserves_filter_decisions() -> None:
    profile = load_search_profile(PROJECT_ROOT / "config" / "search_profile.yaml")
    engine = HardFilterEngine(profile)
    baseline = FixtureIngestionProvider().fetch_listings()[0]

    def changed(**updates: object) -> PropertyListing:
        data = baseline.model_dump(exclude={"price_per_m2_pln"})
        data.update(updates)
        return PropertyListing.model_validate(data)

    provider = StubIngestionProvider(
        [
            baseline,
            changed(source_listing_id="review", has_parking=None),
            changed(source_listing_id="reject", area_m2=59.9),
        ]
    )

    results = ingest_and_filter(provider, engine)

    assert [result.listing for result in results] == provider.listings
    assert [result.decision for result in results] == [
        FilterDecision.MATCH,
        FilterDecision.REVIEW,
        FilterDecision.REJECT,
    ]
