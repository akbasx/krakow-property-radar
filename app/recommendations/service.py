"""Selection and delivered-state policy using the existing opportunity scorer."""

import json
import os
import re
import unicodedata
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from enum import StrEnum

from dotenv import load_dotenv
from sqlalchemy import inspect, select

from app.analytics import ListingMarketContext
from app.database.conversion import ensure_utc, record_to_listing
from app.database.models import (
    ListingRecord,
    PropertyClusterMember,
    RecommendationRecord,
)
from app.deduplication import (
    POSSIBLE_DUPLICATE_GUARD_SCORE,
    ListingSnapshot,
    MatchType,
    compare_listings,
    completeness_score,
    select_representative,
)
from app.filters import FilterDecision, HardFilterEngine
from app.models.property_listing import PropertyListing, PropertyType
from app.scoring import DEFAULT_SHORTLIST_THRESHOLD, OpportunityScore, OpportunityScorer
from app.translation.real_estate_glossary import TRANSLATION_NORMALIZATION_VERSION


class RecommendationCategory(StrEnum):
    """Recommendation context, separate from the absolute opportunity tier."""

    ABSOLUTE = "ABSOLUTE"
    BEST_AVAILABLE = "BEST_AVAILABLE"


@dataclass(frozen=True)
class RecommendationSettings:
    max_age_days: int = 30
    resend_score_delta: int = 10
    cooldown_days: int = 14
    best_available_min_score: int = 30

    @classmethod
    def from_environment(cls):
        load_dotenv(override=False)
        settings = cls(
            max_age_days=int(os.getenv("TOP_PICKS_MAX_AGE_DAYS", "30")),
            resend_score_delta=int(os.getenv("TOP_PICKS_RESEND_SCORE_DELTA", "10")),
            cooldown_days=int(os.getenv("TOP_PICKS_COOLDOWN_DAYS", "14")),
            best_available_min_score=int(
                os.getenv("TOP_PICKS_BEST_AVAILABLE_MIN_SCORE", "30")
            ),
        )
        if any(
            value <= 0
            for value in (
                settings.max_age_days,
                settings.resend_score_delta,
                settings.cooldown_days,
            )
        ):
            raise ValueError("Top Picks settings must be positive integers.")
        if not 0 <= settings.best_available_min_score < DEFAULT_SHORTLIST_THRESHOLD:
            raise ValueError(
                "TOP_PICKS_BEST_AVAILABLE_MIN_SCORE must be between 0 and 64."
            )
        return settings


@dataclass(frozen=True)
class Candidate:
    listing: PropertyListing
    opportunity: OpportunityScore
    decision: FilterDecision
    last_seen: datetime
    translated_title_tr: str | None = None
    category: RecommendationCategory = RecommendationCategory.ABSOLUTE
    inventory_rank: int = 0
    inventory_total: int = 0
    database_id: int = 0
    market_context: ListingMarketContext | None = None


def features(listing):
    return [
        name
        for name in ("has_parking", "has_garden", "has_terrace", "has_balcony")
        if getattr(listing, name) is True
    ]


class RecommendationService:
    def __init__(self, repository, profile, settings=None):
        self.repository = repository
        self.profile = profile
        self.filter = HardFilterEngine(profile)
        self.scorer = OpportunityScorer(profile)
        self.settings = settings or RecommendationSettings()

    def candidates(
        self,
        *,
        limit=5,
        min_score=65,
        property_type: PropertyType | None = None,
        now=None,
    ):
        now = now or datetime.now(UTC)
        from app.monitoring.market_benchmark import build_market_context_service

        market_context_service = build_market_context_service(
            self.repository, now=now
        )
        ranked = []
        previous_by_identity = {}
        with self.repository.session_factory() as session:
            records = session.scalars(select(ListingRecord)).all()
            representative_ids = _representative_listing_ids(session, records)
            for record in records:
                if record.id not in representative_ids:
                    continue
                last_seen = ensure_utc(record.last_seen_at)
                if not now - timedelta(days=self.settings.max_age_days) <= last_seen <= now:
                    continue
                listing = record_to_listing(record)
                if property_type is not None and listing.property_type is not property_type:
                    continue
                filtered = self.filter.evaluate(listing)
                if filtered.decision is FilterDecision.REJECT:
                    continue
                opportunity = self.scorer.score(listing, filtered)
                category = self._category(opportunity.score, min_score)
                ranked.append(
                    Candidate(
                        listing,
                        opportunity,
                        filtered.decision,
                        last_seen,
                        record.translated_title_tr
                        if record.translation_source_title == listing.title
                        and record.translation_normalization_version
                        == TRANSLATION_NORMALIZATION_VERSION
                        else None,
                        category or RecommendationCategory.BEST_AVAILABLE,
                        database_id=record.id,
                        market_context=market_context_service.evaluate(
                            listing, listing_id=record.id
                        ),
                    )
                )
                previous_by_identity[(listing.source, listing.source_listing_id)] = (
                    session.scalar(
                        select(RecommendationRecord)
                        .where(RecommendationRecord.listing_id == record.id)
                        .order_by(
                            RecommendationRecord.recommended_at.desc(),
                            RecommendationRecord.id.desc(),
                        )
                        .limit(1)
                    )
                )

        ranked.sort(key=self._ranking_key)
        total = len(ranked)
        eligible = []
        for rank, candidate in enumerate(ranked, 1):
            category = self._category(candidate.opportunity.score, min_score)
            if category is None:
                continue
            candidate = replace(
                candidate,
                category=category,
                inventory_rank=rank,
                inventory_total=total,
            )
            previous = previous_by_identity[
                (candidate.listing.source, candidate.listing.source_listing_id)
            ]
            if previous is None or self.improved(candidate, previous, now):
                eligible.append(candidate)

        absolute = [
            candidate
            for candidate in eligible
            if candidate.category is RecommendationCategory.ABSOLUTE
        ]
        relative = [
            candidate
            for candidate in eligible
            if candidate.category is RecommendationCategory.BEST_AVAILABLE
        ]
        return self._suppress_near_duplicates(absolute + relative, limit)

    def _category(self, score, min_score):
        if score >= max(DEFAULT_SHORTLIST_THRESHOLD, min_score):
            return RecommendationCategory.ABSOLUTE
        if self.settings.best_available_min_score <= score < DEFAULT_SHORTLIST_THRESHOLD:
            return RecommendationCategory.BEST_AVAILABLE
        return None

    def _ranking_key(self, candidate):
        listing = candidate.listing
        in_city = listing.city.casefold() == self.profile.location.city.casefold()
        location_values = {
            value.casefold()
            for value in (listing.district, listing.neighbourhood)
            if value
        }
        preferred = any(
            area.casefold() in location_values for area in self.profile.preferred_areas
        )
        return (
            -candidate.opportunity.score,
            candidate.decision is not FilterDecision.MATCH,
            not in_city,
            not preferred,
            -candidate.last_seen.timestamp(),
            candidate.database_id,
            listing.source,
            listing.source_listing_id,
        )

    @staticmethod
    def _suppress_near_duplicates(candidates, limit):
        selected = []
        fingerprints = set()
        for candidate in candidates:
            fingerprint = _recommendation_fingerprint(candidate.listing)
            if fingerprint in fingerprints:
                continue
            possible_index = next(
                (
                    index
                    for index, existing in enumerate(selected)
                    if _is_guarded_possible_duplicate(candidate, existing)
                ),
                None,
            )
            if possible_index is not None:
                existing = selected[possible_index]
                if _possible_representative_key(candidate) < _possible_representative_key(
                    existing
                ):
                    fingerprints.discard(
                        _recommendation_fingerprint(existing.listing)
                    )
                    selected[possible_index] = candidate
                    fingerprints.add(fingerprint)
                continue
            if len(selected) == limit:
                continue
            fingerprints.add(fingerprint)
            selected.append(candidate)
        return selected

    def improved(self, candidate, previous, now):
        cooldown_applies = (
            candidate.category is RecommendationCategory.BEST_AVAILABLE
            or candidate.opportunity.score >= 80
        )
        return (
            candidate.listing.price_pln < previous.price_pln
            or candidate.opportunity.score
            >= previous.score + self.settings.resend_score_delta
            or (candidate.opportunity.score >= 80 and previous.score < 80)
            or bool(set(features(candidate.listing)) - set(json.loads(previous.features)))
            or (
                cooldown_applies
                and now - ensure_utc(previous.recommended_at)
                >= timedelta(days=self.settings.cooldown_days)
            )
        )

    def record_delivery(self, listing, opportunity, *, category=None, now=None):
        category = category or RecommendationCategory.ABSOLUTE
        if opportunity is None or (
            category is RecommendationCategory.ABSOLUTE and not opportunity.shortlisted
        ):
            return
        with self.repository.session_factory.begin() as session:
            record = self.repository._find_record(
                session, listing.source, listing.source_listing_id
            )
            if record is None:
                raise LookupError("Recommendation requires a persisted listing.")
            session.add(
                RecommendationRecord(
                    listing_id=record.id,
                    recommended_at=now or datetime.now(UTC),
                    score=opportunity.score,
                    tier=opportunity.tier.value,
                    price_pln=listing.price_pln,
                    features=json.dumps(features(listing)),
                )
            )

    def send(self, candidates, sender, *, translation=None):
        from app.recommendations.formatter import format_recommendation

        sent = 0
        for candidate in candidates:
            title = candidate.translated_title_tr
            if title is None and translation is not None:
                title = translation.get_or_translate(candidate.listing)
            sender.send_message(format_recommendation(candidate, title))
            self.record_delivery(
                candidate.listing,
                candidate.opportunity,
                category=candidate.category,
            )
            sent += 1
        return sent


def _recommendation_fingerprint(listing):
    location = tuple(
        _normalized(value)
        for value in (
            listing.street,
            listing.neighbourhood,
            listing.district,
            listing.city,
            listing.description,
        )
        if value
    )
    return (
        listing.property_type.value,
        location,
        listing.price_pln,
        round(listing.area_m2, 2),
        listing.rooms,
    )


def _normalized(value):
    value = unicodedata.normalize("NFKD", value.casefold())
    return re.sub(r"[^a-z0-9]+", " ", value).strip()


def _is_guarded_possible_duplicate(first: Candidate, second: Candidate) -> bool:
    assessment = compare_listings(first.listing, second.listing)
    return (
        assessment.match_type is MatchType.POSSIBLE
        and assessment.score >= POSSIBLE_DUPLICATE_GUARD_SCORE
    )


def _possible_representative_key(candidate: Candidate):
    return (
        -candidate.opportunity.score,
        -completeness_score(candidate.listing),
        -candidate.last_seen.timestamp(),
        candidate.database_id,
        candidate.listing.source,
        candidate.listing.source_listing_id,
    )


def _representative_listing_ids(session, records):
    if not inspect(session.get_bind()).has_table("property_cluster_members"):
        return {record.id for record in records}
    memberships = session.execute(
        select(PropertyClusterMember.cluster_id, PropertyClusterMember.listing_id)
    ).all()
    by_id = {record.id: record for record in records}
    clustered_ids = {listing_id for _, listing_id in memberships}
    selected = {record.id for record in records if record.id not in clustered_ids}
    by_cluster = {}
    for cluster_id, listing_id in memberships:
        if listing_id in by_id:
            by_cluster.setdefault(cluster_id, []).append(by_id[listing_id])
    for members in by_cluster.values():
        snapshots = [
            ListingSnapshot(
                record.id,
                record_to_listing(record),
                ensure_utc(record.last_seen_at),
            )
            for record in members
        ]
        selected.add(select_representative(snapshots).database_id)
    return selected
