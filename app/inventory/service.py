"""Filter, score, and persist seeds without creating monitoring events."""

from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime

from app.database.repository import ListingRepository
from app.deduplication import ClusterService, ListingSnapshot, find_possible_duplicates
from app.filters import FilterDecision, HardFilterEngine
from app.inventory.models import InventorySeed
from app.scoring import OpportunityScorer, OpportunityTier


@dataclass(frozen=True, slots=True)
class InventoryImportSummary:
    """Counts from one deterministic seed import."""

    rows: int
    created: int
    updated: int
    filter_counts: Counter[FilterDecision]
    shortlisted: int
    highly_recommended: int
    worth_reviewing: int
    low_priority: int
    possible_duplicates: int


class InventoryService:
    """Apply the existing hard filter and scorer to source-neutral seeds."""

    def __init__(
        self, repository: ListingRepository, filter_engine: HardFilterEngine
    ) -> None:
        self.repository = repository
        self.filter_engine = filter_engine
        self.scorer = OpportunityScorer(filter_engine.profile)

    def import_seeds(self, seeds: list[InventorySeed]) -> InventoryImportSummary:
        """Persist accepted snapshots without events, Telegram, or translation."""

        counts: Counter[FilterDecision] = Counter()
        created = updated = shortlisted = highly = worth = low = 0
        now = datetime.now(UTC)
        for seed in seeds:
            if seed.effective_first_seen_at > seed.last_seen_at:
                raise ValueError("Seed first_seen_at cannot be later than last_seen_at.")
            if seed.last_seen_at > now:
                raise ValueError("Seed last_seen_at cannot be in the future.")
            result = self.filter_engine.evaluate(seed.listing)
            counts[result.decision] += 1
            if result.decision is FilterDecision.REJECT:
                continue
            was_created = self.repository.upsert_seeded_inventory(
                seed.listing,
                first_seen_at=seed.effective_first_seen_at,
                last_seen_at=seed.last_seen_at,
                alternate_source_listing_ids=seed.alternate_source_listing_ids,
            )
            created += int(was_created)
            updated += int(not was_created)
            current = self.repository.get_listing(
                seed.listing.source, seed.listing.source_listing_id
            )
            if current is None:
                raise RuntimeError("Imported inventory could not be reloaded.")
            current_filter = self.filter_engine.evaluate(current)
            opportunity = self.scorer.score(current, current_filter)
            self.repository.save_opportunity_score(
                seed.listing.source,
                seed.listing.source_listing_id,
                opportunity,
                scored_at=now,
            )
            # Match normal ingestion's conservative, source-record-preserving
            # cluster assignment. POSSIBLE matches remain review-only.
            ClusterService(self.repository.session_factory).assign_listing(
                seed.listing.source, seed.listing.source_listing_id
            )
            if opportunity.shortlisted:
                shortlisted += 1
            if opportunity.tier is OpportunityTier.HIGHLY_RECOMMENDED:
                highly += 1
            elif opportunity.tier is OpportunityTier.WORTH_REVIEWING:
                worth += 1
            else:
                low += 1
        snapshots = [
            ListingSnapshot(index, seed.listing, seed.last_seen_at)
            for index, seed in enumerate(seeds, start=1)
        ]
        return InventoryImportSummary(
            rows=len(seeds),
            created=created,
            updated=updated,
            filter_counts=counts,
            shortlisted=shortlisted,
            highly_recommended=highly,
            worth_reviewing=worth,
            low_priority=low,
            possible_duplicates=len(find_possible_duplicates(snapshots)),
        )
