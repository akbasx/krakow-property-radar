"""Tests for shortlist persistence, display, and offline rescoring."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import Engine, func, select
from sqlalchemy.orm import sessionmaker

from app.config_loader import load_search_profile
from app.database import ListingRepository, create_database_engine, initialize_database
from app.database.models import PriceHistoryRecord
from app.filters import HardFilterEngine
from app.models.property_listing import PropertyCondition
from app.monitoring.rescore import rescore_repository
from app.monitoring.shortlist import format_shortlist
from app.scoring import OpportunityScore, OpportunityTier
from app.sources import MockSourceAdapter

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def make_repository(tmp_path: Path) -> tuple[Engine, ListingRepository]:
    engine = create_database_engine(f"sqlite:///{tmp_path / 'shortlist.db'}")
    initialize_database(engine)
    return engine, ListingRepository(sessionmaker(engine, expire_on_commit=False))


def test_shortlist_cli_output_uses_score_then_recent_order(tmp_path: Path) -> None:
    engine, repository = make_repository(tmp_path)
    baseline = MockSourceAdapter().fetch_listings()[0]
    older = baseline.model_copy(update={"source_listing_id": "older", "title": "Older"})
    newer = baseline.model_copy(update={"source_listing_id": "newer", "title": "Newer"})
    best = baseline.model_copy(update={"source_listing_id": "best", "title": "Best"})
    for listing in (older, newer, best):
        repository.upsert_observation(listing)
    base_time = datetime(2026, 1, 1, tzinfo=UTC)
    worth = OpportunityScore(70, OpportunityTier.WORTH_REVIEWING, [], [])
    repository.save_opportunity_score("mock", "older", worth, scored_at=base_time)
    repository.save_opportunity_score(
        "mock", "newer", worth, scored_at=base_time + timedelta(hours=1)
    )
    repository.save_opportunity_score(
        "mock",
        "best",
        OpportunityScore(90, OpportunityTier.HIGHLY_RECOMMENDED, [], []),
        scored_at=base_time,
    )

    output = format_shortlist(repository, min_score=65, limit=20)
    lines = output.splitlines()
    assert "Score | Tier | Type | Location" in lines[0]
    titles = [
        next(name for name in ("Best", "Newer", "Older") if name in line)
        for line in lines[1:]
    ]
    assert titles == [
        "Best",
        "Newer",
        "Older",
    ]
    engine.dispose()


def test_rescore_updates_metadata_without_creating_events_or_sending(tmp_path: Path) -> None:
    engine, repository = make_repository(tmp_path)
    listing = MockSourceAdapter().fetch_listings()[0].model_copy(
        update={
            "price_pln": 550_000,
            "area_m2": 95.0,
            "district": "Dębniki",
            "construction_year": 2022,
            "condition": PropertyCondition.MODERN,
        }
    )
    repository.upsert_observation(listing)
    profile = load_search_profile(PROJECT_ROOT / "config/search_profile.yaml")

    summary = rescore_repository(repository, HardFilterEngine(profile))

    assert summary.total == 1
    assert summary.shortlisted == 1
    assert len(repository.list_shortlisted()) == 1
    with repository.session_factory() as session:
        event_rows = session.scalar(select(func.count()).select_from(PriceHistoryRecord))
    assert event_rows == 0
    engine.dispose()
