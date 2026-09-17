"""Small orchestration functions for the ingestion pipeline."""

from app.filters.hard_filter import FilterResult, HardFilterEngine
from app.ingestion.base import IngestionProvider


def ingest_and_filter(
    provider: IngestionProvider, filter_engine: HardFilterEngine
) -> list[FilterResult]:
    """Ingest normalized listings and evaluate each against hard requirements."""

    return [filter_engine.evaluate(listing) for listing in provider.fetch_listings()]

