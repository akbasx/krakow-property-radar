"""Read-only current-profile inventory statistics."""

from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app.database.conversion import ensure_utc, record_to_listing
from app.database.models import ListingRecord
from app.database.repository import SEEDED_ORIGIN, ListingRepository
from app.filters import FilterDecision, HardFilterEngine
from app.scoring import OpportunityScorer, OpportunityTier


@dataclass(frozen=True, slots=True)
class InventoryStatus:
    known: int
    recently_seen: int
    seeded: int
    monitored: int
    filter_counts: Counter[FilterDecision]
    shortlisted: int
    highly_recommended: int
    worth_reviewing: int


def calculate_inventory_status(
    repository: ListingRepository,
    filter_engine: HardFilterEngine,
    *,
    max_age_days: int = 30,
    now: datetime | None = None,
) -> InventoryStatus:
    """Re-evaluate persisted rows without mutating score or shortlist metadata."""

    reference = now or datetime.now(UTC)
    threshold = reference - timedelta(days=max_age_days)
    scorer = OpportunityScorer(filter_engine.profile)
    filters: Counter[FilterDecision] = Counter()
    known = recent = seeded = monitored = shortlisted = highly = worth = 0
    with repository.session_factory() as session:
        for record in session.scalars(select(ListingRecord)):
            known += 1
            recent += int(threshold <= ensure_utc(record.last_seen_at) <= reference)
            if record.inventory_origin == SEEDED_ORIGIN:
                seeded += 1
            else:
                monitored += 1
            listing = record_to_listing(record)
            filtered = filter_engine.evaluate(listing)
            filters[filtered.decision] += 1
            if filtered.decision is FilterDecision.REJECT:
                continue
            opportunity = scorer.score(listing, filtered)
            shortlisted += int(opportunity.shortlisted)
            highly += int(opportunity.tier is OpportunityTier.HIGHLY_RECOMMENDED)
            worth += int(opportunity.tier is OpportunityTier.WORTH_REVIEWING)
    return InventoryStatus(
        known=known,
        recently_seen=recent,
        seeded=seeded,
        monitored=monitored,
        filter_counts=filters,
        shortlisted=shortlisted,
        highly_recommended=highly,
        worth_reviewing=worth,
    )
