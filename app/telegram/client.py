"""Focused outbound Telegram Bot API client."""

import logging
from collections.abc import Mapping
from typing import Any

import httpx

from app.telegram.settings import TelegramSettings


class TelegramDeliveryError(RuntimeError):
    """Sanitized failure raised when Telegram delivery does not succeed."""


def suppress_telegram_http_request_logging() -> None:
    """Prevent third-party HTTP loggers from exposing Bot API URLs with tokens."""

    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)


class TelegramClient:
    """Send HTML-formatted messages through the Telegram Bot API."""

    def __init__(
        self,
        settings: TelegramSettings,
        *,
        http_client: httpx.Client | None = None,
        timeout_seconds: float = 10.0,
    ) -> None:
        suppress_telegram_http_request_logging()
        self._settings = settings
        self._http_client = http_client
        self._timeout = timeout_seconds

    def send_message(
        self, text: str, *, reply_markup: Mapping[str, object] | None = None
    ) -> None:
        """Send one message, converting transport and API errors safely."""

        payload = {
            "chat_id": self._settings.chat_id,
            "text": text,
            "parse_mode": "HTML",
            "link_preview_options": {"is_disabled": False},
        }
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        self._post("sendMessage", payload)

    def send_message_to_chat(self, chat_id: int, text: str) -> None:
        """Send a compact control-worker reply to an already authorized chat."""

        self._post("sendMessage", {"chat_id": chat_id, "text": text})

    def send_card(self, chat_id, text, *, reply_markup):
        """Send one intentional HTML browsing card and retain its Telegram identity."""
        body = self._post("sendMessage", {
            "chat_id": chat_id, "text": text, "parse_mode": "HTML",
            "link_preview_options": {"is_disabled": True}, "reply_markup": reply_markup,
        })
        result = body.get("result")
        if not isinstance(result, dict) or type(result.get("message_id")) is not int:
            raise TelegramDeliveryError("Telegram returned an invalid card receipt.")
        return result

    def edit_message_text(self, *, chat_id, message_id, text, reply_markup):
        """Navigate/refresh one HTML card, without sending additional messages."""
        try:
            return self._post("editMessageText", {
                "chat_id": chat_id, "message_id": message_id, "text": text,
                "parse_mode": "HTML", "link_preview_options": {"is_disabled": True},
                "reply_markup": reply_markup,
            }).get("result")
        except TelegramDeliveryError as error:
            if "message is not modified" not in str(error).lower():
                raise
            return None

    def get_updates(self, *, offset: int, timeout: int) -> list[dict[str, object]]:
        """Long-poll for inbound updates without exposing the request URL in errors."""

        body = self._post(
            "getUpdates", {"offset": offset, "timeout": timeout}, timeout=timeout + 10
        )
        result = body.get("result")
        if not isinstance(result, list):
            raise TelegramDeliveryError("Telegram returned an invalid updates response.")
        return [item for item in result if isinstance(item, dict)]

    def answer_callback_query(self, callback_query_id: str, text: str) -> None:
        """Acknowledge a button press promptly with a short user-visible result."""

        self._post("answerCallbackQuery", {"callback_query_id": callback_query_id, "text": text})

    def edit_message_reply_markup(
        self, *, chat_id: int, message_id: int, reply_markup: Mapping[str, object]
    ) -> None:
        """Refresh only inline controls, preserving the original property alert body."""

        self._post(
            "editMessageReplyMarkup",
            {"chat_id": chat_id, "message_id": message_id, "reply_markup": reply_markup},
        )

    def _post(
        self, method: str, payload: Mapping[str, object], *, timeout: float | None = None
    ) -> dict[str, Any]:
        """Call one Bot API method with sanitized transport/API failures."""

        url = f"https://api.telegram.org/bot{self._settings.bot_token}/{method}"
        try:
            if self._http_client is None:
                with httpx.Client(timeout=timeout or self._timeout) as client:
                    response = client.post(url, json=payload)
            else:
                response = self._http_client.post(
                    url, json=payload, timeout=timeout or self._timeout
                )
            response.raise_for_status()
            body = response.json()
            if not isinstance(body, dict) or body.get("ok") is not True:
                raise TelegramDeliveryError(self._response_error(response, body))
        except TelegramDeliveryError:
            raise
        except httpx.HTTPStatusError as error:
            raise TelegramDeliveryError(
                self._response_error(error.response)
            ) from None
        except httpx.TimeoutException:
            raise TelegramDeliveryError("Telegram request timed out.") from None
        except httpx.HTTPError as error:
            raise TelegramDeliveryError(
                f"Telegram transport failed ({type(error).__name__})."
            ) from None
        except (ValueError, TypeError):
            raise TelegramDeliveryError("Telegram returned an invalid response.") from None
        return body

    def _response_error(self, response: httpx.Response, body=None) -> str:
        if body is None:
            try:
                body = response.json()
            except (ValueError, TypeError):
                body = None
        description = body.get("description") if isinstance(body, dict) else None
        if isinstance(description, str):
            description = description.replace(self._settings.bot_token, "[REDACTED]")
        snippet = response.text[:300].replace(self._settings.bot_token, "[REDACTED]")
        details = f"HTTP {response.status_code}"
        if description:
            details += f": {description}"
        if snippet:
            details += f"; response={snippet!r}"
        return f"Telegram rejected the message ({details})."
