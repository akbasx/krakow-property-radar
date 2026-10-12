"""Inbound Telegram controls backed by the existing buyer follow-up service."""

import logging
import time
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Protocol

from app.database.models import TelegramControlState
from app.recommendations.decisions import (
    BuyerDecision,
    BuyerDecisionService,
    DecisionFilter,
    format_decisions,
)
from app.recommendations.followup import BuyerFollowupService, FollowupStatus, parse_warsaw_viewing
from app.telegram.controls import action_status, build_followup_keyboard, parse_followup_callback

LOGGER = logging.getLogger(__name__)


class TelegramControlApi(Protocol):
    """Narrow Bot API contract for the local long-polling worker."""

    def get_updates(self, *, offset: int, timeout: int) -> list[dict[str, object]]: ...

    def answer_callback_query(self, callback_query_id: str, text: str) -> None: ...

    def edit_message_reply_markup(
        self, *, chat_id: int, message_id: int, reply_markup: dict[str, object]
    ) -> None: ...

    def send_message_to_chat(self, chat_id: int, text: str) -> None: ...


class TelegramControlStateService:
    """Persist one monotonic Telegram update checkpoint in the application database."""

    def __init__(self, session_factory) -> None:
        self.session_factory = session_factory

    def last_update_id(self) -> int:
        with self.session_factory() as session:
            state = session.get(TelegramControlState, 1)
            return state.last_update_id if state is not None else 0

    def mark_processed(self, update_id: int) -> None:
        """Advance monotonically after an update has been handled or safely ignored."""

        with self.session_factory.begin() as session:
            state = session.get(TelegramControlState, 1)
            if state is None:
                session.add(
                    TelegramControlState(
                        id=1,
                        last_update_id=update_id,
                        updated_at=datetime.now(UTC),
                    )
                )
            elif update_id > state.last_update_id:
                state.last_update_id = update_id
                state.updated_at = datetime.now(UTC)


class TelegramControlService:
    """Authorize and route compact callbacks without duplicating workflow logic."""

    def __init__(
        self,
        followups: BuyerFollowupService,
        api: TelegramControlApi,
        *,
        allowed_user_id: int | None = None,
        allowed_user_ids: Sequence[int] = (),
        buyer_labels: Mapping[int, str] | None = None,
        top20=None,
    ) -> None:
        self._followups = followups
        self._api = api
        ids = tuple(allowed_user_ids) or ((allowed_user_id,) if allowed_user_id else ())
        if allowed_user_id is not None and allowed_user_id not in ids:
            raise ValueError("Legacy allowed user must be included in the active buyers.")
        decisions = BuyerDecisionService(followups.session_factory, ids)
        self._allowed_user_ids = frozenset(decisions.active_buyer_ids)
        self._decisions = decisions
        if allowed_user_id is not None and not allowed_user_ids and not decisions.is_ready():
            # Keep the original single-buyer workflow until explicit migration.
            self._decisions = None
        else:
            decisions.require_ready()
        self._buyer_labels = dict(buyer_labels or {})
        self._top20 = top20

    def process_update(self, update: object) -> None:
        """Process one structurally valid update; malformed input is intentionally inert."""

        if not isinstance(update, dict):
            return
        callback = update.get("callback_query")
        if isinstance(callback, dict):
            self._process_callback(callback)
            return
        message = update.get("message")
        if isinstance(message, dict):
            self._process_command(message)

    def _process_callback(self, callback: dict[str, object]) -> None:
        callback_id = callback.get("id")
        user_id = _nested_int(callback, "from", "id")
        if not isinstance(callback_id, str):
            return
        if user_id not in self._allowed_user_ids:
            self._answer(callback_id, "Not authorized.")
            LOGGER.warning("Unauthorized Telegram follow-up callback ignored.")
            return
        from app.telegram.top20 import parse_navigation
        navigation = parse_navigation(callback.get("data"))
        if navigation is not None and self._top20 is not None:
            chat_id = _nested_int(callback, "message", "chat", "id")
            message_id = _nested_int(callback, "message", "message_id")
            self._answer(callback_id, "Opening Top 20…")
            if chat_id is not None and message_id is not None:
                try:
                    self._top20.edit(chat_id, message_id, *navigation)
                except Exception as error:
                    LOGGER.warning("Top 20 navigation failed (%s).", _safe_error(error))
                    self._reply(chat_id, "This page is unavailable. Use /top20 for a fresh view.")
            return
        parsed = parse_followup_callback(callback.get("data"))
        if parsed is None:
            self._answer(callback_id, "Unsupported action.")
            return
        listing_id, action = parsed
        if action == "STATUS":
            if self._decisions is None:
                self._answer(callback_id, "Use the buttons below to update follow-up.")
                return
            try:
                snapshot = self._decisions.get(listing_id)
            except LookupError, ValueError:
                self._answer(callback_id, "Unable to read this property.")
                return
            self._answer(callback_id, format_decisions(snapshot, self._buyer_labels)[:200])
            self._refresh_controls(callback, self._followups.get(listing_id))
            return
        if action == "VIEWING":
            self._answer(callback_id, f"Send /viewing {listing_id} YYYY-MM-DD HH:MM")
            return
        status = action_status(action)
        assert status is not None
        try:
            personal = {
                "FAVORITE": BuyerDecision.INTERESTED,
                "REJECTED": BuyerDecision.REJECTED,
                "NEEDS_INFO": BuyerDecision.NEEDS_INFO,
            }.get(action)
            if personal is not None and self._decisions is not None:
                self._decisions.set_decision(listing_id, user_id, personal)
                snapshot = self._followups.get(listing_id)
            else:
                personal = None
                snapshot = self._followups.set_status(listing_id, status)
        except LookupError, ValueError:
            self._answer(callback_id, "Unable to update this property.")
            return
        self._answer(
            callback_id,
            (
                f"Your decision: {personal.value}"
                if personal is not None
                else f"Follow-up: {snapshot.status.value}"
            ),
        )
        self._refresh_controls(callback, snapshot)
        LOGGER.info(
            "Telegram property action applied: listing_id=%s action=%s",
            snapshot.listing_id,
            action,
        )

    def _process_command(self, message: dict[str, object]) -> None:
        user_id = _nested_int(message, "from", "id")
        if user_id not in self._allowed_user_ids:
            return
        chat_id = _nested_int(message, "chat", "id")
        text = message.get("text")
        if chat_id is None or not isinstance(text, str):
            return
        parts = text.strip().split()
        command = parts[0].split("@", 1)[0] if parts else ""
        if command == "/top20" and self._top20 is not None:
            if len(parts) != 1:
                self._reply(chat_id, "Use /top20 to open the current calibrated rankings.")
                return
            try:
                self._top20.send(chat_id)
            except Exception as error:
                LOGGER.warning("Top 20 delivery failed (%s).", _safe_error(error))
                self._reply(chat_id, "Top 20 is temporarily unavailable. Please try again.")
            return
        if self._decisions is not None and command in {"/shortlist", "/shared", "/decisions"}:
            self._process_decision_command(chat_id, user_id, command, parts)
            return
        if command == "/viewed":
            self._process_viewed_command(chat_id, parts)
            return
        if command != "/viewing":
            if parts and parts[0].startswith("/"):
                self._reply(
                    chat_id, "Unsupported command. Use /viewing <listing-id> YYYY-MM-DD HH:MM"
                )
            return
        if len(parts) != 4:
            self._reply(chat_id, "Usage: /viewing <listing-id> YYYY-MM-DD HH:MM")
            return
        try:
            listing_id = int(parts[1])
            value = f"{parts[2]} {parts[3]}"
            viewing_at = parse_warsaw_viewing(value)
            snapshot = self._followups.book_viewing(listing_id, viewing_at)
        except LookupError, ValueError:
            self._reply(chat_id, "Invalid property or viewing time. Use YYYY-MM-DD HH:MM.")
            return
        self._reply(
            chat_id,
            f"DB {snapshot.listing_id} follow-up: VIEWING_BOOKED at "
            f"{viewing_at.strftime('%Y-%m-%d %H:%M')} Europe/Warsaw.",
        )

    def _process_viewed_command(self, chat_id: int, parts: list[str]) -> None:
        """Mark an authorized property as viewed; detailed impressions stay in the CLI."""

        if len(parts) != 2:
            self._reply(chat_id, "Usage: /viewed <listing-id>")
            return
        try:
            snapshot = self._followups.set_status(int(parts[1]), FollowupStatus.VIEWED)
        except LookupError, ValueError:
            self._reply(chat_id, "Invalid property or follow-up transition.")
            return
        self._reply(
            chat_id,
            f"DB {snapshot.listing_id} follow-up: VIEWED. "
            "Use the CLI to add detailed viewing observations.",
        )

    def _process_decision_command(
        self,
        chat_id: int,
        user_id: int,
        command: str,
        parts: list[str],
    ) -> None:
        assert self._decisions is not None
        try:
            if command == "/decisions":
                if len(parts) != 2:
                    raise ValueError
                snapshot = self._decisions.get(int(parts[1]))
                followup = self._followups.get(snapshot.listing_id)
                self._reply(
                    chat_id,
                    f"DB {snapshot.listing_id} | {followup.status.value}\n"
                    + format_decisions(snapshot, self._buyer_labels),
                )
                return
            if len(parts) != 1:
                raise ValueError
            filter_ = DecisionFilter.SHARED if command == "/shared" else DecisionFilter.INTERESTED
            snapshots = self._decisions.query(filter_, user_id=user_id)
            lines = ["Shared shortlist" if command == "/shared" else "Your interested properties"]
            # Bound each reply and explicitly limit larger lists.
            for snapshot in snapshots[:20]:
                lines.append(
                    f"DB {snapshot.listing_id}\n" + format_decisions(snapshot, self._buyer_labels)
                )
            if not snapshots:
                lines.append("None.")
            if len(snapshots) > 20:
                lines.append("Showing first 20; use the local buyer-decisions report for all.")
            text = "\n\n".join(lines)
            for start in range(0, len(text), 4000):
                self._reply(chat_id, text[start : start + 4000])
        except LookupError, ValueError:
            self._reply(chat_id, "Use /shortlist, /shared, or /decisions <listing-id>.")

    def _refresh_controls(self, callback: dict[str, object], snapshot) -> None:
        chat_id = _nested_int(callback, "message", "chat", "id")
        message_id = _nested_int(callback, "message", "message_id")
        if chat_id is None or message_id is None:
            return
        try:
            from app.telegram.top20 import page_context
            context = page_context(callback.get("message"))
            if context is not None and self._top20 is not None:
                self._top20.edit(chat_id, message_id, *context)
                return
            self._api.edit_message_reply_markup(
                chat_id=chat_id,
                message_id=message_id,
                reply_markup=build_followup_keyboard(
                    snapshot.listing_id,
                    snapshot.status,
                    decisions=(
                        self._decisions.get(snapshot.listing_id)
                        if self._decisions is not None else None
                    ),
                    labels=self._buyer_labels,
                    legacy=self._decisions is None,
                ),
            )
        except Exception as error:  # A stale/deleted Telegram message must not undo the DB state.
            LOGGER.warning("Telegram control refresh failed (%s).", _safe_error(error))

    def _answer(self, callback_id: str, text: str) -> None:
        try:
            self._api.answer_callback_query(callback_id, text)
        except Exception as error:
            LOGGER.warning("Telegram callback acknowledgement failed (%s).", _safe_error(error))

    def _reply(self, chat_id: int, text: str) -> None:
        try:
            self._api.send_message_to_chat(chat_id, text)
        except Exception as error:
            LOGGER.warning("Telegram control reply failed (%s).", _safe_error(error))


class TelegramControlWorker:
    """Single local long-poll consumer with bounded backoff and durable offset."""

    def __init__(
        self,
        api: TelegramControlApi,
        controls: TelegramControlService,
        state: TelegramControlStateService,
        *,
        poll_timeout: int = 30,
        sleep=time.sleep,
    ) -> None:
        self._api = api
        self._controls = controls
        self._state = state
        self._poll_timeout = poll_timeout
        self._sleep = sleep

    def run_once(self) -> int:
        """Poll once and checkpoint every valid update ID, including ignored input."""

        updates = self._api.get_updates(
            offset=self._state.last_update_id() + 1, timeout=self._poll_timeout
        )
        processed = 0
        for update in updates:
            update_id = update.get("update_id")
            if not isinstance(update_id, int) or update_id <= self._state.last_update_id():
                continue
            try:
                self._controls.process_update(update)
            except Exception as error:  # Isolate a malformed update from the next one.
                LOGGER.warning(
                    "Telegram control update %s failed (%s).", update_id, _safe_error(error)
                )
            finally:
                self._state.mark_processed(update_id)
            processed += 1
        return processed

    def run_forever(self) -> None:
        """Poll until interrupted, retrying temporary API failures without busy looping."""

        failures = 0
        while True:
            try:
                self.run_once()
                failures = 0
            except KeyboardInterrupt:
                LOGGER.info("Telegram control worker stopped.")
                return
            except Exception as error:
                failures += 1
                delay = min(30, 2 ** min(failures, 5))
                LOGGER.warning(
                    "Telegram control poll failed; retrying in %ss (%s).",
                    delay,
                    _safe_error(error),
                )
                try:
                    self._sleep(delay)
                except KeyboardInterrupt:
                    LOGGER.info("Telegram control worker stopped.")
                    return


def _nested_int(value: dict[str, object], *path: str) -> int | None:
    current: object = value
    for part in path:
        if not isinstance(current, dict):
            return None
        current = current.get(part)
    return current if type(current) is int else None


def _safe_error(error: Exception) -> str:
    return type(error).__name__
