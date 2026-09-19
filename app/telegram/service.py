"""Notification orchestration kept separate from monitoring."""

from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Protocol

from app.events.models import ListingEventType
from app.monitoring.service import MonitoringResult
from app.telegram.formatter import TelegramMessageFormatter
from app.telegram.policy import NotificationPolicy
from app.translation.service import TitleTranslationService


class MessageSender(Protocol):
    """Minimal outbound client contract used by the notification service."""

    def send_message(
        self, text: str, *, reply_markup: Mapping[str, object] | None = None
    ) -> None:
        """Send one rendered message."""
        ...


@dataclass(frozen=True, slots=True)
class NotificationResult:
    """Structured notification attempt or policy skip."""

    sent: bool
    skipped_reason: str | None
    rendered_message: str | None
    event_type: ListingEventType | None


class TelegramNotificationService:
    """Apply policy, format alerts, and optionally deliver them."""

    def __init__(
        self,
        client: MessageSender | None = None,
        *,
        dry_run: bool = False,
        policy: NotificationPolicy | None = None,
        formatter: TelegramMessageFormatter | None = None,
        translation_service: TitleTranslationService | None = None,
    ) -> None:
        self._client = client
        self._dry_run = dry_run
        self._policy = policy or NotificationPolicy()
        self._formatter = formatter or TelegramMessageFormatter()
        self._translation_service = translation_service

    def notify(self, monitoring_result: MonitoringResult) -> NotificationResult:
        """Notify for an eligible result or return a structured skip."""

        prepared = self.prepare(monitoring_result)
        if prepared.rendered_message is None:
            return prepared
        if self._dry_run:
            return NotificationResult(
                sent=False,
                skipped_reason="Dry run: message was not sent.",
                rendered_message=prepared.rendered_message,
                event_type=prepared.event_type,
            )
        self.send_rendered(prepared.rendered_message)
        return NotificationResult(
            sent=True,
            skipped_reason=None,
            rendered_message=prepared.rendered_message,
            event_type=prepared.event_type,
        )

    def prepare(self, monitoring_result: MonitoringResult) -> NotificationResult:
        """Apply policy and render without delivering to Telegram."""

        event = monitoring_result.listing_event
        event_type = event.event_type if event is not None else None
        policy_result = self._policy.evaluate(monitoring_result)
        if not policy_result.should_notify:
            return NotificationResult(
                sent=False,
                skipped_reason=policy_result.skipped_reason,
                rendered_message=None,
                event_type=event_type,
            )

        if self._translation_service is not None:
            translated_title = self._translation_service.get_or_translate(
                monitoring_result.listing
            )
            monitoring_result = replace(
                monitoring_result, translated_title_tr=translated_title
            )
        message = self._formatter.format(monitoring_result)
        return NotificationResult(False, None, message, event_type)

    def send_rendered(
        self, message: str, *, reply_markup: Mapping[str, object] | None = None
    ) -> None:
        """Deliver one already-rendered durable outbox payload."""

        if self._dry_run:
            return
        if self._client is None:
            raise RuntimeError("Telegram client is required when dry_run is false.")
        if reply_markup is None:
            self._client.send_message(message)
        else:
            self._client.send_message(message, reply_markup=reply_markup)
