"""Listing deduplication and conservative cross-source clustering."""

from app.deduplication.cross_source import (
    AUTO_CLUSTER_MIN_SCORE,
    ClusterService,
    DuplicateAssessment,
    ListingSnapshot,
    MatchType,
    PossibleDuplicateCandidate,
    compare_listings,
    find_possible_duplicates,
    select_representative,
)

__all__ = [
    "AUTO_CLUSTER_MIN_SCORE",
    "ClusterService",
    "DuplicateAssessment",
    "ListingSnapshot",
    "MatchType",
    "PossibleDuplicateCandidate",
    "compare_listings",
    "find_possible_duplicates",
    "select_representative",
]
