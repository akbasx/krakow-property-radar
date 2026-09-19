"""Directly testable policy for deciding which events notify."""

from dataclasses import dataclass

from app.events.models import ListingEventType
from app.filters.hard_filter import FilterDecision
from app.models.search_profile import SearchProfile
from app.monitoring.service import MonitoringResult
from app.scoring import BuyerAssessmentService, RecommendationClass

LOW_PRIORITY_REASON = "Buyer fit is LOW_PRIORITY; immediate notification is suppressed."
DUPLICATE_NEW_REASON = "Cross-source duplicate NEW notification is suppressed."


@dataclass(frozen=True, slots=True)
class NotificationPolicyResult:
    """Policy outcome with a reason when notification is skipped."""

    should_notify: bool
    skipped_reason: str | None


class NotificationPolicy:
    """Notify eligible events unless buyer fit is currently low priority."""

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
        if result.opportunity_score is not None:
            assessment = self._buyer_assessor.assess(
                result.listing,
                result.filter_result,
                result.opportunity_score,
                result.market_context,
            )
            if assessment.recommendation_class is RecommendationClass.LOW_PRIORITY:
                return NotificationPolicyResult(False, LOW_PRIORITY_REASON)
        return NotificationPolicyResult(True, None)
