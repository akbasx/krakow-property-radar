"""Tests for the read-only complete-inventory score view."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy.orm import sessionmaker

from app.config_loader import load_search_profile
from app.database import ListingRepository, create_database_engine, initialize_database
from app.filters import HardFilterEngine
from app.monitoring.inventory_scores import format_inventory_scores
from app.scoring import OpportunityScore, OpportunityTier
from app.sources import MockSourceAdapter


def test_score_view_includes_non_shortlisted_and_excludes_rejects(
    tmp_path: Path,
) -> None:
    engine = create_database_engine(f"sqlite:///{tmp_path / 'scores.db'}")
    initialize_database(engine)
    repository = ListingRepository(sessionmaker(engine, expire_on_commit=False))
    baseline = MockSourceAdapter().fetch_listings()[0]
    now = datetime(2026, 9, 17, 12, 0, tzinfo=UTC)
    listings = (
        baseline.model_copy(update={"source_listing_id": "lower", "title": "Lower"}),
        baseline.model_copy(update={"source_listing_id": "higher", "title": "Higher"}),
        baseline.model_copy(
            update={
                "source_listing_id": "rejected",
                "title": "Rejected",
                "price_pln": 2_000_000,
            }
        ),
    )
    for listing in listings:
        repository.upsert_observation(listing, observed_at=now)
    repository.save_opportunity_score(
        "mock",
        "lower",
        OpportunityScore(20, OpportunityTier.NORMAL, ["Lower reason"], []),
    )
    repository.save_opportunity_score(
        "mock",
        "higher",
        OpportunityScore(
            40, OpportunityTier.NORMAL, ["Higher reason"], ["A caution"]
        ),
    )
    repository.save_opportunity_score(
        "mock",
        "rejected",
        OpportunityScore(90, OpportunityTier.HIGHLY_RECOMMENDED, [], []),
    )

    output = format_inventory_scores(
        repository,
        HardFilterEngine(load_search_profile("config/search_profile.yaml")),
        limit=100,
        min_score=0,
        recent_since=now - timedelta(days=1),
        show_reasons=True,
    )

    assert "Known scored listings: 2" in output
    assert "Min score: 20" in output
    assert "Max score: 40" in output
    assert "Average score: 30" in output
    assert "Median score: 30" in output
    assert "35-49: 1" in output
    assert "0-34: 1" in output
    assert "REJECT excluded: 1" in output
    assert output.index("Higher") < output.index("Lower")
    assert "Rejected" not in output
    assert "Reasons: Higher reason" in output
    assert "Cautions: A caution" in output
    shortlist_titles = {
        row.listing.title for row in repository.list_shortlisted(min_score=0)
    }
    assert "Higher" not in shortlist_titles
    assert "Lower" not in shortlist_titles
    engine.dispose()


def test_score_view_applies_minimum_limit_and_recent_cutoff(tmp_path: Path) -> None:
    engine = create_database_engine(f"sqlite:///{tmp_path / 'scores.db'}")
    initialize_database(engine)
    repository = ListingRepository(sessionmaker(engine, expire_on_commit=False))
    baseline = MockSourceAdapter().fetch_listings()[0]
    now = datetime(2026, 9, 17, 12, 0, tzinfo=UTC)
    for identity, score, observed_at in (
        ("shown", 50, now),
        ("below", 49, now),
        ("stale", 80, now - timedelta(days=60)),
    ):
        listing = baseline.model_copy(
            update={"source_listing_id": identity, "title": identity.title()}
        )
        repository.upsert_observation(listing, observed_at=observed_at)
        repository.save_opportunity_score(
            "mock",
            identity,
            OpportunityScore(score, OpportunityTier.NORMAL, [], []),
        )

    output = format_inventory_scores(
        repository,
        HardFilterEngine(load_search_profile("config/search_profile.yaml")),
        limit=1,
        min_score=50,
        recent_since=now - timedelta(days=30),
    )

    assert "Known scored listings: 1" in output
    assert "Shown" in output
    assert "Below" not in output
    assert "Stale" not in output
    engine.dispose()
