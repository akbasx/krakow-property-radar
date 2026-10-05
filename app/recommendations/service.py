"""Selection and delivered-state policy using the existing opportunity scorer."""

import json
import os
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from enum import StrEnum

from dotenv import load_dotenv
from pydantic import ValidationError
from sqlalchemy import func, inspect, select

from app.analytics import ListingMarketContext
from app.database.conversion import ensure_utc, record_to_listing
from app.database.models import (
    ListingRecord,
    ManualListingEnrichment,
    PropertyClusterMember,
    RecommendationRecord,
)
from app.deduplication import (
    ListingSnapshot,
    group_possible_duplicates,
    select_representative,
)
from app.filters import FilterDecision, HardFilterEngine
from app.manual_enrichment import apply_manual_facts
from app.models.property_listing import PropertyListing, PropertyType
from app.scoring import (
    DEFAULT_SHORTLIST_THRESHOLD,
    BuyerAssessment,
    BuyerAssessmentService,
    OpportunityScore,
    OpportunityScorer,
)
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
    buyer_assessment: BuyerAssessment | None = None
    confirmed_cluster_size: int = 1
    possible_duplicate_ids: tuple[int, ...] = ()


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
        self.buyer_assessor = BuyerAssessmentService(profile)
        self.settings = settings or RecommendationSettings()

    def candidates(
        self,
        *,
        limit=5,
        min_score=65,
        property_type: PropertyType | None = None,
        now=None,
        buyer_only=False,
        buyer_report=False,
        preserve_possible_duplicates=False,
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
            cluster_sizes = _confirmed_cluster_sizes(session)
            # Representatives were chosen from raw source facts, exactly as
            # enrichment target resolution does. Overlay only their own manual
            # facts; market observations continue to use unmodified source facts.
            manual_by_id = _manual_facts_by_id(session)
            previous_by_id = {} if buyer_report else None
            for record in records:
                if record.id not in representative_ids:
                    continue
                last_seen = ensure_utc(record.last_seen_at)
                if not now - timedelta(days=self.settings.max_age_days) <= last_seen <= now:
                    continue
                candidate = self._assess_record(
                    record, market_context_service, manual=manual_by_id.get(record.id),
                    property_type=property_type
                )
                if candidate is None:
                    continue
                listing = candidate.listing
                category = self._category(candidate.opportunity.score, min_score)
                ranked.append(
                    replace(
                        candidate,
                        category=category or RecommendationCategory.BEST_AVAILABLE,
                        confirmed_cluster_size=cluster_sizes.get(record.id, 1),
                    )
                )
                if previous_by_id is None:
                    previous_by_id = _latest_recommendations(session)
                previous_by_identity[(listing.source, listing.source_listing_id)] = (
                    previous_by_id.get(record.id)
                )

        ranked.sort(key=self._ranking_key)
        total = len(ranked)
        eligible = []
        for rank, candidate in enumerate(ranked, 1):
            category = self._category(candidate.opportunity.score, min_score)
            if category is None and not buyer_report:
                continue
            candidate = replace(
                candidate,
                category=category or RecommendationCategory.BEST_AVAILABLE,
                inventory_rank=rank,
                inventory_total=total,
            )
            if buyer_only and not candidate.buyer_assessment.useful_candidate:
                continue
            previous = previous_by_identity.get(
                (candidate.listing.source, candidate.listing.source_listing_id)
            )
            if buyer_report or previous is None or self.improved(candidate, previous, now):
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
        ranked_candidates = absolute + relative
        if preserve_possible_duplicates:
            return ranked_candidates[:limit]
        return self._suppress_near_duplicates(ranked_candidates, limit)

    def buyer_candidates(self, **kwargs):
        """Return only useful buyer-facing candidates for read-only Top Picks."""

        return self.candidates(buyer_only=True, **kwargs)

    def buyer_ranking_candidates(self, **kwargs):
        """Return a read-only buyer report including low-priority candidates."""

        return self.candidates(buyer_report=True, **kwargs)

    def launch_inventory_candidates(self, *, now, excluded):
        """Assess every source row for an offline launch, without history/age gates.

        Scoring and market semantics remain owned by the existing services. This
        deliberately does not select representatives or suppress possible pairs.
        Invalid facts are reported, never repaired or persisted.
        """
        from app.analytics import BenchmarkSettings
        from app.monitoring.market_benchmark import build_market_context_service

        market = build_market_context_service(
            self.repository, BenchmarkSettings(), now=now, skip_invalid=True
        )
        candidates = []
        with self.repository.session_factory() as session:
            records = session.scalars(select(ListingRecord).order_by(ListingRecord.id)).all()
            manual_by_id = _manual_facts_by_id(session)
            targets = {}
            invalid = {}
            if inspect(session.get_bind()).has_table("manual_listing_enrichments"):
                # Launch assesses all rows, including nonrepresentatives. Resolve
                # their canonical manual-fact owner once from raw cluster facts,
                # just as effective_listing does, without per-row SQL.
                _representative_listing_ids(session, records, targets=targets, invalid=invalid)
            for record in records:
                if record.id in invalid:
                    excluded.append({"listing_id": record.id, "reason": invalid[record.id]})
                    continue
                try:
                    candidate = self._assess_record(
                        record, market, manual=manual_by_id.get(targets.get(record.id, record.id))
                    )
                except (ValidationError, ValueError, TypeError) as error:
                    excluded.append({"listing_id": record.id, "reason": type(error).__name__})
                    continue
                if candidate is None:
                    excluded.append({"listing_id": record.id, "reason": "hard_filter_reject"})
                else:
                    candidates.append(candidate)
        return self.order_candidates(candidates)

    def _assess_record(self, record, market, *, manual=None, property_type=None):
        listing = apply_manual_facts(record_to_listing(record), manual)
        if property_type is not None and listing.property_type is not property_type:
            return None
        filtered = self.filter.evaluate(listing)
        if filtered.decision is FilterDecision.REJECT:
            return None
        opportunity = self.scorer.score(listing, filtered)
        context = market.evaluate(listing, listing_id=record.id)
        assessment = self.buyer_assessor.assess(listing, filtered, opportunity, context)
        return Candidate(
            listing, opportunity, filtered.decision, ensure_utc(record.last_seen_at),
            translated_title_tr=(
                record.translated_title_tr
                if record.translation_source_title == listing.title
                and record.translation_normalization_version == TRANSLATION_NORMALIZATION_VERSION
                else None
            ),
            category=self._category(opportunity.score, DEFAULT_SHORTLIST_THRESHOLD)
            or RecommendationCategory.BEST_AVAILABLE,
            database_id=record.id,
            market_context=context,
            buyer_assessment=assessment,
        )

    def order_candidates(self, candidates):
        """Stable final buyer order; launch adapters must not reproduce this key."""
        return sorted(candidates, key=self._ranking_key)

    @staticmethod
    def buyer_priority(candidate):
        """Score equivalence before presentation/recency/identity tie breakers."""
        assessment = candidate.buyer_assessment
        assert assessment is not None
        return (-assessment.ranking_score, -assessment.personal_score)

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
        assessment = candidate.buyer_assessment
        assert assessment is not None
        return (
            *self.buyer_priority(candidate),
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
        # Confirmed duplicate clusters were reduced to one representative before
        # ranking. Extremely strong POSSIBLE groups are presentation-only: source
        # records and cluster tables remain untouched.
        if len(candidates) <= 1:
            return candidates[:limit]
        rank_by_id = {candidate.database_id: index for index, candidate in enumerate(candidates)}
        snapshots = [
            ListingSnapshot(
                candidate.database_id,
                candidate.listing,
                candidate.last_seen,
            )
            for candidate in candidates
        ]
        grouped_ids = {}
        for group in group_possible_duplicates(snapshots):
            if len(group) <= 1:
                continue
            ids = tuple(item.database_id for item in group)
            winner = min(
                ids,
                key=rank_by_id.__getitem__,
            )
            for database_id in ids:
                grouped_ids[database_id] = (
                    winner,
                    tuple(item for item in ids if item != database_id),
                )

        selected = []
        for candidate in candidates:
            winner, related = grouped_ids.get(
                candidate.database_id, (candidate.database_id, ())
            )
            if winner != candidate.database_id:
                continue
            if related:
                candidate = replace(candidate, possible_duplicate_ids=related)
            selected.append(candidate)
            if len(selected) >= limit:
                break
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
        from app.telegram.controls import followup_reply_markup

        sent = 0
        for candidate in candidates:
            # Resolve persisted source identity before any delivery; never use an
            # unverified/stale candidate DB ID for actionable callback data.
            with self.repository.session_factory() as session:
                record = self.repository._find_record(
                    session, candidate.listing.source, candidate.listing.source_listing_id
                )
                if record is None:
                    raise LookupError("Recommendation requires a persisted listing.")
                listing_id = record.id
            markup = followup_reply_markup(self.repository, listing_id)
            title = candidate.translated_title_tr
            if title is None and translation is not None:
                title = translation.get_or_translate(candidate.listing)
            sender.send_message(format_recommendation(candidate, title), reply_markup=markup)
            self.record_delivery(
                candidate.listing,
                candidate.opportunity,
                category=candidate.category,
            )
            sent += 1
        return sent


def _manual_facts_by_id(session):
    if not inspect(session.get_bind()).has_table("manual_listing_enrichments"):
        return {}
    return {
        manual.listing_id: manual
        for manual in session.scalars(select(ManualListingEnrichment))
    }


def _representative_listing_ids(session, records, *, targets=None, invalid=None):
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
        try:
            snapshots = [
                ListingSnapshot(
                    record.id,
                    record_to_listing(record),
                    ensure_utc(record.last_seen_at),
                )
                for record in members
            ]
            representative_id = select_representative(snapshots).database_id
        except (ValidationError, ValueError, TypeError) as error:
            if invalid is None:
                raise
            # Canonical resolution was unassessable for every member before
            # integration too. Report the defect; never invent a new owner.
            invalid.update({record.id: type(error).__name__ for record in members})
            continue
        selected.add(representative_id)
        if targets is not None:
            targets.update({record.id: representative_id for record in members})
    return selected


def _latest_recommendations(session):
    """One latest delivery per listing, preserving timestamp then ID tie order."""

    latest = select(
        RecommendationRecord.id,
        func.row_number().over(
            partition_by=RecommendationRecord.listing_id,
            order_by=(RecommendationRecord.recommended_at.desc(), RecommendationRecord.id.desc()),
        ).label("position"),
    ).subquery()
    return {
        record.listing_id: record
        for record in session.scalars(
            select(RecommendationRecord)
            .join(latest, latest.c.id == RecommendationRecord.id)
            .where(latest.c.position == 1)
        )
    }


def _confirmed_cluster_sizes(session):
    if not inspect(session.get_bind()).has_table("property_cluster_members"):
        return {}
    memberships = session.execute(
        select(PropertyClusterMember.cluster_id, PropertyClusterMember.listing_id)
    ).all()
    counts = {}
    for cluster_id, _ in memberships:
        counts[cluster_id] = counts.get(cluster_id, 0) + 1
    return {listing_id: counts[cluster_id] for cluster_id, listing_id in memberships}
