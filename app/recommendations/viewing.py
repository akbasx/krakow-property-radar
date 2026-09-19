"""Structured, buyer-authored post-viewing impressions.

Listing facts and automated buyer-fit ranking remain untouched.  This module
only stores and presents an in-person observation against the existing manual
follow-up identity.
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum

from sqlalchemy import inspect, select

from app.database.conversion import ensure_utc
from app.database.models import BuyerViewingEvaluation
from app.recommendations.followup import BuyerFollowupService, FollowupStatus


class OverallImpression(StrEnum):
    VERY_GOOD = "VERY_GOOD"
    GOOD = "GOOD"
    MIXED = "MIXED"
    POOR = "POOR"


class ConditionImpression(StrEnum):
    VERY_GOOD = "VERY_GOOD"
    GOOD = "GOOD"
    AVERAGE = "AVERAGE"
    NEEDS_WORK = "NEEDS_WORK"


class LocationImpression(StrEnum):
    VERY_GOOD = "VERY_GOOD"
    GOOD = "GOOD"
    MIXED = "MIXED"
    POOR = "POOR"


class NoiseLevel(StrEnum):
    QUIET = "QUIET"
    ACCEPTABLE = "ACCEPTABLE"
    NOISY = "NOISY"
    UNKNOWN = "UNKNOWN"


class NaturalLight(StrEnum):
    GOOD = "GOOD"
    AVERAGE = "AVERAGE"
    POOR = "POOR"
    UNKNOWN = "UNKNOWN"


class LayoutQuality(StrEnum):
    GOOD = "GOOD"
    AVERAGE = "AVERAGE"
    POOR = "POOR"
    UNKNOWN = "UNKNOWN"


class RenovationConcern(StrEnum):
    NONE = "NONE"
    MINOR = "MINOR"
    MODERATE = "MODERATE"
    MAJOR = "MAJOR"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True, slots=True)
class ViewingEvaluationSnapshot:
    followup_id: int
    overall_impression: OverallImpression | None
    condition_impression: ConditionImpression | None
    location_impression: LocationImpression | None
    noise_level: NoiseLevel | None
    natural_light: NaturalLight | None
    layout_quality: LayoutQuality | None
    renovation_concern: RenovationConcern | None
    created_at: datetime
    updated_at: datetime


class BuyerViewingEvaluationService:
    """Persist partial viewing impressions without altering listing facts or scores."""

    def __init__(self, session_factory) -> None:
        self.session_factory = session_factory
        self._followups = BuyerFollowupService(session_factory)

    def get(self, listing_id: int) -> ViewingEvaluationSnapshot | None:
        """Read an evaluation through the resolved physical follow-up identity."""

        followup = self._followups.get(listing_id)
        if followup.id is None:
            return None
        with self.session_factory() as session:
            if "buyer_viewing_evaluations" not in inspect(session.get_bind()).get_table_names():
                return None
            record = session.scalar(
                select(BuyerViewingEvaluation).where(
                    BuyerViewingEvaluation.followup_id == followup.id
                )
            )
            return _snapshot(record) if record is not None else None

    def get_many(self, listing_ids: list[int]) -> dict[int, ViewingEvaluationSnapshot]:
        return {
            listing_id: evaluation
            for listing_id in listing_ids
            if (evaluation := self.get(listing_id)) is not None
        }

    def set(
        self,
        listing_id: int,
        *,
        overall_impression: OverallImpression | None = None,
        condition_impression: ConditionImpression | None = None,
        location_impression: LocationImpression | None = None,
        noise_level: NoiseLevel | None = None,
        natural_light: NaturalLight | None = None,
        layout_quality: LayoutQuality | None = None,
        renovation_concern: RenovationConcern | None = None,
        now: datetime | None = None,
    ) -> ViewingEvaluationSnapshot:
        """Create or partially update a real post-viewing observation.

        An evaluation requires an explicit VIEWED or FAVORITE state.  A booking
        alone is not an observation and is never silently promoted.
        """

        values = {
            "overall_impression": overall_impression,
            "condition_impression": condition_impression,
            "location_impression": location_impression,
            "noise_level": noise_level,
            "natural_light": natural_light,
            "layout_quality": layout_quality,
            "renovation_concern": renovation_concern,
        }
        if not any(value is not None for value in values.values()):
            raise ValueError("Provide at least one viewing evaluation field.")
        followup = self._followups.get(listing_id)
        if followup.id is None or followup.status not in {
            FollowupStatus.VIEWED,
            FollowupStatus.FAVORITE,
        }:
            raise ValueError("Viewing evaluation requires follow-up status VIEWED or FAVORITE.")
        timestamp = ensure_utc(now or datetime.now(UTC))
        with self.session_factory.begin() as session:
            record = session.scalar(
                select(BuyerViewingEvaluation).where(
                    BuyerViewingEvaluation.followup_id == followup.id
                )
            )
            if record is None:
                record = BuyerViewingEvaluation(
                    followup_id=followup.id,
                    created_at=timestamp,
                    updated_at=timestamp,
                )
                session.add(record)
            for field, value in values.items():
                if value is not None:
                    setattr(record, field, value.value)
            record.updated_at = timestamp
            session.flush()
            return _snapshot(record)


def _snapshot(record: BuyerViewingEvaluation) -> ViewingEvaluationSnapshot:
    return ViewingEvaluationSnapshot(
        followup_id=record.followup_id,
        overall_impression=_enum(OverallImpression, record.overall_impression),
        condition_impression=_enum(ConditionImpression, record.condition_impression),
        location_impression=_enum(LocationImpression, record.location_impression),
        noise_level=_enum(NoiseLevel, record.noise_level),
        natural_light=_enum(NaturalLight, record.natural_light),
        layout_quality=_enum(LayoutQuality, record.layout_quality),
        renovation_concern=_enum(RenovationConcern, record.renovation_concern),
        created_at=ensure_utc(record.created_at),
        updated_at=ensure_utc(record.updated_at),
    )


def _enum(enum_type, value: str | None):
    return enum_type(value) if value is not None else None
