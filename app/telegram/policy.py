"""Directly testable policy for deciding which events notify."""

from dataclasses import dataclass
from decimal import Decimal

from app.analytics.market_benchmark import EvidenceQuality, RelativeLabel
from app.events.models import ListingEventType
from app.filters.hard_filter import FilterDecision
from app.location_classification import BuyerLocationClass
from app.models.property_listing import PropertyCondition
from app.models.search_profile import SearchProfile
from app.monitoring.service import MonitoringResult
from app.scoring import (
    BuyerAssessment,
    BuyerAssessmentService,
    RecommendationClass,
    RecommendationConfidence,
)

LOW_PRIORITY_REASON = "Buyer fit is LOW_PRIORITY; immediate notification is suppressed."
DUPLICATE_NEW_REASON = "Cross-source duplicate NEW notification is suppressed."
WORTH_NEEDS_INFO_REASON = (
    "WORTH_REVIEWING retained in inventory; more buyer-critical information is needed."
)
WORTH_RANKING_REASON = (
    "WORTH_REVIEWING retained in inventory; evidence is not strong enough for an immediate alert."
)
WORTH_OUTSIDE_AREA_REASON = (
    "WORTH_REVIEWING retained in inventory; outside-area value evidence is not exceptional."
)
WORTH_SCORE_FLOOR = 60
WORTH_SCORE_REASON = (
    "WORTH_REVIEWING retained in inventory; buyer score is below the "
    f"{WORTH_SCORE_FLOOR}-point alert floor."
)
PRICE_DROP_MIN_PLN = Decimal("3000")
PRICE_DROP_MIN_PERCENT = Decimal("0.005")
PRICE_DROP_REASON = (
    "Price drop is below the meaningful notification threshold; "
    "the price change remains recorded in listing history."
)


@dataclass(frozen=True, slots=True)
class NotificationPolicyResult:
    """Policy outcome with a reason when notification is skipped."""

    should_notify: bool
    skipped_reason: str | None


class NotificationPolicy:
    """Notify strong fits and selectively alert on worth-reviewing listings."""

    _notifiable_events = {ListingEventType.NEW, ListingEventType.PRICE_DROP}
    _notifiable_filters = {FilterDecision.MATCH, FilterDecision.REVIEW}

    def __init__(self, profile: SearchProfile | None = None) -> None:
        self._buyer_assessor = BuyerAssessmentService(profile)

    def evaluate(self, result: MonitoringResult) -> NotificationPolicyResult:
        if result.filter_result.decision not in self._notifiable_filters:
            return NotificationPolicyResult(False, "Listing was rejected by hard filters.")
        if result.listing_event is None:
            return NotificationPolicyResult(False, "No listing event is available.")
        if (
            result.cross_source_duplicate
            and result.listing_event.event_type is ListingEventType.NEW
        ):
            return NotificationPolicyResult(
                False, DUPLICATE_NEW_REASON
            )
        if result.listing_event.event_type not in self._notifiable_events:
            return NotificationPolicyResult(
                False,
                f"Event type {result.listing_event.event_type.value} is not notifiable.",
            )
        if (
            result.listing_event.event_type is ListingEventType.PRICE_DROP
            and not _is_meaningful_price_drop(result)
        ):
            return NotificationPolicyResult(False, PRICE_DROP_REASON)
        if result.opportunity_score is not None:
            assessment = self._buyer_assessor.assess(
                result.listing,
                result.filter_result,
                result.opportunity_score,
                result.market_context,
            )
            if assessment.recommendation_class is RecommendationClass.LOW_PRIORITY:
                return NotificationPolicyResult(False, LOW_PRIORITY_REASON)
            if assessment.recommendation_class is RecommendationClass.WORTH_REVIEWING:
                return _worth_review_notification(result, assessment, self._buyer_assessor.profile)
        return NotificationPolicyResult(True, None)


def _is_meaningful_price_drop(result: MonitoringResult) -> bool:
    """Apply the exact monetary threshold only to PRICE_DROP notifications."""

    event = result.listing_event
    if event is None or event.previous_price_pln is None:
        return False
    drop = Decimal(event.previous_price_pln) - Decimal(event.current_price_pln)
    required_drop = max(
        PRICE_DROP_MIN_PLN,
        Decimal(event.previous_price_pln) * PRICE_DROP_MIN_PERCENT,
    )
    return drop >= required_drop


def _worth_review_notification(
    result: MonitoringResult,
    assessment: BuyerAssessment,
    profile: SearchProfile | None,
) -> NotificationPolicyResult:
    """Alert on complete WORTH fits, or incomplete ones with multiple strong signals."""

    if (
        assessment.location_class is BuyerLocationClass.OUTSIDE_TARGET_AREA
        and not assessment.value_compensation_applied
    ):
        return NotificationPolicyResult(False, WORTH_OUTSIDE_AREA_REASON)
    if assessment.ranking_score < WORTH_SCORE_FLOOR:
        return NotificationPolicyResult(False, WORTH_SCORE_REASON)

    listing = result.listing
    needs_info = (
        listing.has_parking is None
        or listing.construction_year is None
        or assessment.detected_condition is PropertyCondition.UNKNOWN
        or not _has_trustworthy_street(listing)
    )
    if not needs_info:
        return NotificationPolicyResult(True, None)

    # A high score alone is insufficient: confidence and verified parking must
    # support it. Unknown locality receives no location credit, but is not a veto.
    high_quality_fit = (
        assessment.ranking_score >= 70
        and assessment.confidence is RecommendationConfidence.HIGH
        and listing.has_parking is True
    )
    market = result.market_context
    supported_value_fit = (
        market is not None
        and market.evidence_quality is EvidenceQuality.HIGH
        and market.relative_label is RelativeLabel.LOWER_THAN_KNOWN_MEDIAN
        and not market.sensitivity_material
        and assessment.ranking_score >= 65
        and assessment.confidence is not RecommendationConfidence.LOW
        and listing.has_parking is True
        and listing.rooms >= 3
        and listing.area_m2 >= (profile.area.min_m2 + 5 if profile else 65)
        and assessment.location_class
        in {BuyerLocationClass.KRAKOW, BuyerLocationClass.NEAR_KRAKOW}
    )
    if high_quality_fit or supported_value_fit or assessment.value_compensation_applied:
        return NotificationPolicyResult(True, None)
    if listing.has_parking is None:
        return NotificationPolicyResult(False, WORTH_NEEDS_INFO_REASON)
    return NotificationPolicyResult(False, WORTH_RANKING_REASON)


def _has_trustworthy_street(listing) -> bool:
    """Match shortlist readiness without turning malformed street data into evidence."""

    if not listing.street:
        return False
    normalized_street = " ".join(listing.street.split()).casefold()
    normalized_title = " ".join(listing.title.split()).casefold()
    descriptive_markers = ("mieszkan", "apartament", "miejsce parking", "pokoj")
    return normalized_title not in normalized_street and not any(
        marker in normalized_street for marker in descriptive_markers
    )
