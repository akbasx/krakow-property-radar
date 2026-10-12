"""Tests for source-neutral pre-monitoring inventory imports."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

from app.config_loader import load_search_profile
from app.database import ListingRepository, create_database_engine, initialize_database
from app.database.models import ListingRecord, PriceHistoryRecord, RecommendationRecord
from app.database.repository import MONITORED_ORIGIN, SEEDED_ORIGIN
from app.filters import FilterDecision, HardFilterEngine
from app.inventory import InventoryImportError, InventoryService, load_inventory_file
from app.inventory.models import InventorySeed
from app.inventory.status import calculate_inventory_status
from app.models.property_listing import PropertyListing
from app.recommendations.service import RecommendationService, RecommendationSettings
from app.scoring import RecommendationClass


@pytest.fixture
def inventory_components(tmp_path: Path):
    engine = create_database_engine(f"sqlite:///{tmp_path / 'inventory.db'}")
    initialize_database(engine)
    repository = ListingRepository(sessionmaker(engine, expire_on_commit=False))
    filter_engine = HardFilterEngine(load_search_profile("config/search_profile.yaml"))
    yield engine, repository, filter_engine
    engine.dispose()


def row(identity: str = "seed-1", **changes: object) -> dict[str, object]:
    values: dict[str, object] = {
        "observed_at": datetime.now(UTC).isoformat(),
        "source": "authorized_export",
        "source_listing_id": identity,
        "url": f"https://example.invalid/{identity}",
        "title": "Mieszkanie z ogrodem",
        "transaction_type": "sale",
        "property_type": "apartment",
        "market_type": "secondary",
        "price_pln": 600_000,
        "area_m2": 90.0,
        "rooms": 3,
        "city": "Kraków",
        "district": "Dębniki",
        "construction_year": 2020,
        "condition": "modern",
        "has_parking": True,
        "has_garden": True,
    }
    values.update(changes)
    return values


def test_json_and_csv_load_into_shared_property_listing(tmp_path: Path) -> None:
    json_path = tmp_path / "inventory.json"
    json_path.write_text(json.dumps({"listings": [row()]}), encoding="utf-8")
    csv_path = tmp_path / "inventory.csv"
    csv_path.write_text(
        "observed_at,source,source_listing_id,url,title,transaction_type,"
        "property_type,market_type,price_pln,area_m2,rooms,city,has_parking\n"
        f"{datetime.now(UTC).isoformat()},export,csv-1,https://example.invalid/csv-1,"
        "Dom,sale,house,secondary,650000,100.0,4,Kraków,true\n",
        encoding="utf-8",
    )

    json_seed = load_inventory_file(json_path)[0]
    csv_seed = load_inventory_file(csv_path)[0]

    assert json_seed.listing.source_listing_id == "seed-1"
    assert csv_seed.listing.price_pln == 650_000
    assert csv_seed.listing.has_parking is True
    assert json_seed.listing.fetched_at == json_seed.observed_at


def test_import_preserves_distinct_first_and_last_seen(tmp_path: Path) -> None:
    path = tmp_path / "inventory.json"
    values = row()
    values.pop("observed_at")
    values["first_seen_at"] = "2026-08-01T08:00:00+02:00"
    values["last_seen_at"] = "2026-08-15T08:00:00+02:00"
    path.write_text(json.dumps([values]), encoding="utf-8")

    seed = load_inventory_file(path)[0]

    assert seed.first_seen_at == datetime(2026, 8, 1, 6, 0, tzinfo=UTC)
    assert seed.last_seen_at == datetime(2026, 8, 15, 6, 0, tzinfo=UTC)


def test_import_requires_honest_observation_time(tmp_path: Path) -> None:
    path = tmp_path / "invalid.json"
    values = row()
    values.pop("observed_at")
    path.write_text(json.dumps([values]), encoding="utf-8")

    with pytest.raises(InventoryImportError, match="last_seen_at"):
        load_inventory_file(path)


def test_seed_import_is_idempotent_event_free_and_top_pick_eligible(
    tmp_path: Path, inventory_components
) -> None:
    _, repository, filter_engine = inventory_components
    path = tmp_path / "inventory.json"
    path.write_text(json.dumps([row()]), encoding="utf-8")
    seeds = load_inventory_file(path)
    service = InventoryService(repository, filter_engine)

    first = service.import_seeds(seeds)
    second = service.import_seeds(seeds)

    assert (first.created, first.shortlisted) == (1, 1)
    assert (second.created, second.updated) == (0, 1)
    assert len(repository.list_listings()) == 1
    assert len(RecommendationService(repository, filter_engine.profile).candidates()) == 1
    with repository.session_factory() as session:
        record = session.scalar(select(ListingRecord))
        assert record is not None and record.inventory_origin == SEEDED_ORIGIN
        assert session.scalar(select(func.count()).select_from(PriceHistoryRecord)) == 0
        assert session.scalar(select(func.count()).select_from(RecommendationRecord)) == 0


def test_import_summary_uses_final_buyer_recommendation_classes(
    inventory_components,
) -> None:
    _, repository, filter_engine = inventory_components
    observed_at = datetime.now(UTC)
    values = [
        row(
            "strong",
            has_parking=True,
            construction_year=2020,
            condition="modern",
            price_pln=600_000,
            area_m2=90.0,
            rooms=3,
        ),
        row(
            "worth",
            has_parking=None,
            construction_year=2020,
            condition="modern",
            price_pln=700_000,
            area_m2=100.0,
            rooms=3,
        ),
        row(
            "low",
            has_parking=None,
            construction_year=None,
            condition=None,
            price_pln=890_000,
            area_m2=60.0,
            rooms=2,
        ),
    ]
    seeds = []
    for item in values:
        item.pop("observed_at")
        seeds.append(InventorySeed(PropertyListing.model_validate(item), observed_at))

    summary = InventoryService(repository, filter_engine).import_seeds(seeds)
    final_classes = {
        candidate.listing.source_listing_id: candidate.buyer_assessment.recommendation_class
        for candidate in RecommendationService(
            repository, filter_engine.profile, RecommendationSettings.from_environment()
        ).buyer_ranking_candidates(limit=10_000)
        if candidate.buyer_assessment is not None
    }

    assert final_classes == {
        "strong": RecommendationClass.STRONG_CANDIDATE,
        "worth": RecommendationClass.WORTH_REVIEWING,
        "low": RecommendationClass.LOW_PRIORITY,
    }
    assert (summary.highly_recommended, summary.worth_reviewing, summary.low_priority) == (
        1,
        1,
        1,
    )


def test_monitoring_observation_upgrades_seed_origin(inventory_components) -> None:
    _, repository, filter_engine = inventory_components
    seed_path_values = row()
    observed_at = datetime.fromisoformat(str(seed_path_values.pop("observed_at")))
    listing = PropertyListing.model_validate(seed_path_values)
    InventoryService(repository, filter_engine).import_seeds(
        [InventorySeed(listing, observed_at)]
    )
    repository.upsert_observation(listing, observed_at=observed_at + timedelta(minutes=1))

    with repository.session_factory() as session:
        record = session.scalar(select(ListingRecord))
        assert record is not None and record.inventory_origin == MONITORED_ORIGIN


def test_seed_persists_source_supplied_first_and_last_seen(
    inventory_components,
) -> None:
    _, repository, filter_engine = inventory_components
    values = row()
    values.pop("observed_at")
    listing = PropertyListing.model_validate(values)
    first_seen = datetime(2026, 8, 1, tzinfo=UTC)
    last_seen = datetime(2026, 9, 1, tzinfo=UTC)

    InventoryService(repository, filter_engine).import_seeds(
        [InventorySeed(listing, last_seen, first_seen)]
    )

    assert repository.get_seen_timestamps(listing.source, listing.source_listing_id) == (
        first_seen,
        last_seen,
    )


def test_status_counts_origins_filters_recency_and_tiers(inventory_components) -> None:
    _, repository, filter_engine = inventory_components
    now = datetime.now(UTC)
    accepted = row("accepted")
    accepted.pop("observed_at")
    InventoryService(repository, filter_engine).import_seeds(
        [InventorySeed(PropertyListing.model_validate(accepted), now)]
    )
    monitored = row("monitored", has_parking=None, price_pln=850_000, area_m2=65.0)
    monitored.pop("observed_at")
    repository.upsert_observation(
        PropertyListing.model_validate(monitored), observed_at=now - timedelta(days=31)
    )

    status = calculate_inventory_status(
        repository, filter_engine, max_age_days=30, now=now
    )

    assert (status.known, status.recently_seen) == (2, 1)
    assert (status.seeded, status.monitored) == (1, 1)
    assert status.filter_counts[FilterDecision.MATCH] == 1
    assert status.filter_counts[FilterDecision.REVIEW] == 1
    assert status.shortlisted == 1
