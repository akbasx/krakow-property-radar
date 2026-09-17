"""Directly testable policy for deciding which events notify."""

from dataclasses import dataclass

from app.events.models import ListingEventType
from app.filters.hard_filter import FilterDecision
from app.monitoring.service import MonitoringResult


@dataclass(frozen=True, slots=True)
class NotificationPolicyResult:
    """Policy outcome with a reason when notification is skipped."""

    should_notify: bool
    skipped_reason: str | None


class NotificationPolicy:
    """Notify only accepted new listings and price drops."""

    _notifiable_events = {ListingEventType.NEW, ListingEventType.PRICE_DROP}
    _notifiable_filters = {FilterDecision.MATCH, FilterDecision.REVIEW}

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
                False, "Cross-source duplicate NEW notification is suppressed."
            )
        if result.listing_event.event_type not in self._notifiable_events:
            return NotificationPolicyResult(
                False,
                f"Event type {result.listing_event.event_type.value} is not notifiable.",
            )
        return NotificationPolicyResult(True, None)
