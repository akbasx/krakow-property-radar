"""Listing deduplication and conservative cross-source clustering."""

from app.deduplication.cross_source import (
    AUTO_CLUSTER_MIN_SCORE,
    ClusterService,
    DuplicateAssessment,
    ListingSnapshot,
    MatchType,
    compare_listings,
    select_representative,
)

__all__ = [
    "AUTO_CLUSTER_MIN_SCORE",
    "ClusterService",
    "DuplicateAssessment",
    "ListingSnapshot",
    "MatchType",
    "compare_listings",
    "select_representative",
]
