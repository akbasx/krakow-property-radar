"""Selection and delivered-state policy using the existing opportunity scorer."""

import json
import os
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from dotenv import load_dotenv
from sqlalchemy import select

from app.database.conversion import ensure_utc, record_to_listing
from app.database.models import ListingRecord, RecommendationRecord
from app.filters import FilterDecision, HardFilterEngine
from app.models.property_listing import PropertyListing
from app.scoring import OpportunityScore, OpportunityScorer


@dataclass(frozen=True)
class RecommendationSettings:
    max_age_days: int = 30
    resend_score_delta: int = 10
    cooldown_days: int = 14

    @classmethod
    def from_environment(cls):
        load_dotenv(override=False)
        values = [int(os.getenv(name, default)) for name, default in (
            ("TOP_PICKS_MAX_AGE_DAYS", "30"),
            ("TOP_PICKS_RESEND_SCORE_DELTA", "10"),
            ("TOP_PICKS_COOLDOWN_DAYS", "14"),
        )]
        if any(value <= 0 for value in values):
            raise ValueError("Top Picks settings must be positive integers.")
        return cls(*values)


@dataclass(frozen=True)
class Candidate:
    listing: PropertyListing
    opportunity: OpportunityScore
    decision: FilterDecision
    last_seen: datetime
    translated_title_tr: str | None = None


def features(listing):
    return [name for name in ("has_parking", "has_garden", "has_terrace", "has_balcony")
            if getattr(listing, name) is True]


class RecommendationService:
    def __init__(self, repository, profile, settings=None):
        self.repository = repository
        self.filter = HardFilterEngine(profile)
        self.scorer = OpportunityScorer(profile)
        self.settings = settings or RecommendationSettings()

    def candidates(self, *, limit=5, min_score=65, now=None):
        now = now or datetime.now(UTC)
        candidates = []
        with self.repository.session_factory() as session:
            for record in session.scalars(select(ListingRecord)):
                last_seen = ensure_utc(record.last_seen_at)
                if not now - timedelta(days=self.settings.max_age_days) <= last_seen <= now:
                    continue
                listing = record_to_listing(record)
                filtered = self.filter.evaluate(listing)
                if filtered.decision is FilterDecision.REJECT:
                    continue
                score = self.scorer.score(listing, filtered)
                if score.score < max(65, min_score):
                    continue
                candidate = Candidate(
                    listing, score, filtered.decision, last_seen,
                    record.translated_title_tr
                    if record.translation_source_title == listing.title else None,
                )
                previous = session.scalar(select(RecommendationRecord).where(
                    RecommendationRecord.listing_id == record.id
                ).order_by(RecommendationRecord.recommended_at.desc(),
                           RecommendationRecord.id.desc()).limit(1))
                if previous is None or self.improved(candidate, previous, now):
                    candidates.append(candidate)
        candidates.sort(key=lambda c: (
            -c.opportunity.score, c.decision is not FilterDecision.MATCH,
            -len(features(c.listing)), -c.last_seen.timestamp(),
            c.listing.source, c.listing.source_listing_id,
        ))
        return candidates[:limit]

    def improved(self, candidate, previous, now):
        return (
            candidate.listing.price_pln < previous.price_pln
            or candidate.opportunity.score >= previous.score + self.settings.resend_score_delta
            or (candidate.opportunity.score >= 80 and previous.score < 80)
            or bool(set(features(candidate.listing)) - set(json.loads(previous.features)))
            or (candidate.opportunity.score >= 80 and
                now - ensure_utc(previous.recommended_at) >=
                timedelta(days=self.settings.cooldown_days))
        )

    def record_delivery(self, listing, opportunity, *, now=None):
        if opportunity is None or not opportunity.shortlisted:
            return
        with self.repository.session_factory.begin() as session:
            record = self.repository._find_record(
                session, listing.source, listing.source_listing_id
            )
            if record is None:
                raise LookupError("Recommendation requires a persisted listing.")
            session.add(RecommendationRecord(
                listing_id=record.id, recommended_at=now or datetime.now(UTC),
                score=opportunity.score, tier=opportunity.tier.value,
                price_pln=listing.price_pln, features=json.dumps(features(listing)),
            ))

    def send(self, candidates, sender, *, translation=None):
        from app.recommendations.formatter import format_recommendation

        sent = 0
        for candidate in candidates:
            title = candidate.translated_title_tr
            if title is None and translation is not None:
                title = translation.get_or_translate(candidate.listing)
            sender.send_message(format_recommendation(candidate, title))
            self.record_delivery(candidate.listing, candidate.opportunity)
            sent += 1
        return sent
