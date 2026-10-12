"""Local utility for rescoring persisted listings without creating events."""

from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.config_loader import load_search_profile
from app.database import (
    DEFAULT_DATABASE_URL,
    ListingRepository,
    create_database_engine,
    initialize_database,
)
from app.database.conversion import record_to_listing
from app.database.models import ListingRecord
from app.filters import FilterDecision, HardFilterEngine
from app.manual_enrichment import apply_manual_facts
from app.recommendations.service import _manual_facts_by_id, _representative_listing_ids
from app.scoring import OpportunityScorer, OpportunityTier

DEFAULT_PROFILE_PATH = Path("config/search_profile.yaml")


@dataclass(frozen=True, slots=True)
class RescoreSummary:
    total: int
    shortlisted: int
    highly_recommended: int
    worth_reviewing: int
    rejected: int


def rescore_repository(
    repository: ListingRepository,
    filter_engine: HardFilterEngine,
) -> RescoreSummary:
    """Refresh scoring metadata only; never create events or notifications."""

    scorer = OpportunityScorer(filter_engine.profile)
    shortlisted = highly_recommended = worth_reviewing = rejected = 0
    # Resolve exactly the same canonical manual-fact owners as buyer ranking,
    # once per inventory rather than querying every row or persisting overlays.
    with repository.session_factory() as session:
        records = session.scalars(select(ListingRecord)).all()
        targets = {}
        _representative_listing_ids(session, records, targets=targets)
        manual = _manual_facts_by_id(session)
        listings = [
            apply_manual_facts(
                record_to_listing(record), manual.get(targets.get(record.id, record.id))
            )
            for record in records
        ]
    for listing in listings:
        filter_result = filter_engine.evaluate(listing)
        if filter_result.decision is FilterDecision.REJECT:
            rejected += 1
            repository.save_opportunity_score(listing.source, listing.source_listing_id, None)
            continue
        opportunity = scorer.score(listing, filter_result)
        repository.save_opportunity_score(
            listing.source, listing.source_listing_id, opportunity
        )
        if opportunity.shortlisted:
            shortlisted += 1
        if opportunity.tier is OpportunityTier.HIGHLY_RECOMMENDED:
            highly_recommended += 1
        elif opportunity.tier is OpportunityTier.WORTH_REVIEWING:
            worth_reviewing += 1
    return RescoreSummary(
        len(listings), shortlisted, highly_recommended, worth_reviewing, rejected
    )


def main() -> int:
    """Migrate and rescore the local SQLite database without external access."""

    engine = create_database_engine(DEFAULT_DATABASE_URL)
    try:
        initialize_database(engine)
        repository = ListingRepository(sessionmaker(engine, expire_on_commit=False))
        profile = load_search_profile(DEFAULT_PROFILE_PATH)
        summary = rescore_repository(repository, HardFilterEngine(profile))
    finally:
        engine.dispose()
    print(f"Rescored: {summary.total}")
    print(f"SHORTLISTED: {summary.shortlisted}")
    print(f"HIGHLY_RECOMMENDED: {summary.highly_recommended}")
    print(f"WORTH_REVIEWING: {summary.worth_reviewing}")
    print(f"REJECT: {summary.rejected}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
