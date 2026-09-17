"""Orchestrate ingestion, hard filtering, persistence, and event detection."""

from dataclasses import dataclass
from datetime import datetime

from app.database.repository import ListingRepository
from app.events.models import ListingEvent
from app.filters.hard_filter import FilterDecision, FilterResult, HardFilterEngine
from app.ingestion.base import IngestionProvider
from app.models.property_listing import PropertyListing


@dataclass(frozen=True, slots=True)
class MonitoringResult:
    """Outcome for one ingested listing across filtering and persistence."""

    listing: PropertyListing
    filter_result: FilterResult
    listing_event: ListingEvent | None
    persistence_skipped: bool
    persistence_skip_reason: str | None


def monitor_provider(
    provider: IngestionProvider,
    filter_engine: HardFilterEngine,
    repository: ListingRepository,
    *,
    observed_at: datetime | None = None,
) -> list[MonitoringResult]:
    """Process one provider batch, persisting only MATCH and REVIEW listings."""

    results: list[MonitoringResult] = []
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
                )
            )
            continue

        event = repository.upsert_observation(listing, observed_at=observed_at)
        results.append(
            MonitoringResult(
                listing=listing,
                filter_result=filter_result,
                listing_event=event,
                persistence_skipped=False,
                persistence_skip_reason=None,
            )
        )
    return results

