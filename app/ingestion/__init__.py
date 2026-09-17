"""Normalized listing ingestion interfaces and local providers."""

from app.ingestion.base import IngestionProvider
from app.ingestion.fixture import FixtureIngestionProvider
from app.ingestion.service import ingest_and_filter

__all__ = ["FixtureIngestionProvider", "IngestionProvider", "ingest_and_filter"]

