"""Orchestrate ingestion, hard filtering, persistence, and event detection."""

from dataclasses import dataclass
from datetime import datetime

from app.analytics import ListingMarketContext
from app.database.repository import ListingRepository
from app.deduplication import ClusterService
from app.events.models import ListingEvent
from app.filters.hard_filter import FilterDecision, FilterResult, HardFilterEngine
from app.ingestion.base import IngestionProvider
from app.models.property_listing import PropertyListing
from app.scoring import OpportunityScore, OpportunityScorer


@dataclass(frozen=True, slots=True)
class MonitoringResult:
    """Outcome for one ingested listing across filtering and persistence."""

    listing: PropertyListing
    filter_result: FilterResult
    listing_event: ListingEvent | None
    persistence_skipped: bool
    persistence_skip_reason: str | None
    opportunity_score: OpportunityScore | None = None
    translated_title_tr: str | None = None
    cross_source_duplicate: bool = False
    market_context: ListingMarketContext | None = None


def monitor_provider(
    provider: IngestionProvider,
    filter_engine: HardFilterEngine,
    repository: ListingRepository,
    *,
    observed_at: datetime | None = None,
    scorer: OpportunityScorer | None = None,
) -> list[MonitoringResult]:
    """Process one provider batch, persisting only MATCH and REVIEW listings."""

    results: list[MonitoringResult] = []
    scorer = scorer or OpportunityScorer(filter_engine.profile)
    for listing in provider.fetch_listings():
        filter_result = filter_engine.evaluate(listing)
        if filter_result.decision is FilterDecision.REJECT:
            results.append(
                MonitoringResult(
                    listing=listing,
                    filter_result=filter_result,
                    listing_event=None,
                    persistence_skipped=True,
                    persistence_skip_reason="Listing was rejected by hard filters.",
                    opportunity_score=None,
                )
            )
            continue

        opportunity = scorer.score(listing, filter_result)
        event = repository.upsert_observation(listing, observed_at=observed_at)
        repository.save_opportunity_score(
            listing.source,
            listing.source_listing_id,
            opportunity,
            scored_at=observed_at,
        )
        assignment = ClusterService(repository.session_factory).assign_listing(
            listing.source, listing.source_listing_id
        )
        from app.monitoring.market_benchmark import build_market_context_service

        market_context = build_market_context_service(
            repository, now=observed_at
        ).evaluate(listing)
        results.append(
            MonitoringResult(
                listing=listing,
                filter_result=filter_result,
                listing_event=event,
                persistence_skipped=False,
                persistence_skip_reason=None,
                opportunity_score=opportunity,
                cross_source_duplicate=assignment.cross_source_duplicate,
                market_context=market_context,
            )
        )
    return results
