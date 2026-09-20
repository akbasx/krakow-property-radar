"""Filter, score, and persist seeds without creating monitoring events."""

from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime

from app.database.repository import ListingRepository
from app.deduplication import ClusterService, ListingSnapshot, find_possible_duplicates
from app.filters import FilterDecision, HardFilterEngine
from app.inventory.models import InventorySeed
from app.recommendations.service import RecommendationService, RecommendationSettings
from app.scoring import OpportunityScorer, RecommendationClass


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
        created = updated = shortlisted = 0
        imported_identities: set[tuple[str, str]] = set()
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
                preserve_existing=seed.preserve_existing,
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
            imported_identities.add((current.source, current.source_listing_id))
            if opportunity.shortlisted:
                shortlisted += 1
        final_classes = Counter(
            candidate.buyer_assessment.recommendation_class
            for candidate in RecommendationService(
                self.repository,
                self.filter_engine.profile,
                RecommendationSettings.from_environment(),
            ).buyer_ranking_candidates(limit=10_000)
            if candidate.buyer_assessment is not None
            and (candidate.listing.source, candidate.listing.source_listing_id)
            in imported_identities
        )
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
            highly_recommended=final_classes[RecommendationClass.STRONG_CANDIDATE],
            worth_reviewing=final_classes[RecommendationClass.WORTH_REVIEWING],
            low_priority=final_classes[RecommendationClass.LOW_PRIORITY],
            possible_duplicates=len(find_possible_duplicates(snapshots)),
        )
