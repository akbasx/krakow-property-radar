"""Focused outbound Telegram Bot API client."""

import httpx

from app.telegram.settings import TelegramSettings


class TelegramDeliveryError(RuntimeError):
    """Sanitized failure raised when Telegram delivery does not succeed."""


class TelegramClient:
    """Send HTML-formatted messages through the Telegram Bot API."""

    def __init__(
        self,
        settings: TelegramSettings,
        *,
        http_client: httpx.Client | None = None,
        timeout_seconds: float = 10.0,
    ) -> None:
        self._settings = settings
        self._http_client = http_client
        self._timeout = timeout_seconds

    def send_message(self, text: str) -> None:
        """Send one message, converting transport and API errors safely."""

        url = f"https://api.telegram.org/bot{self._settings.bot_token}/sendMessage"
        payload = {
            "chat_id": self._settings.chat_id,
            "text": text,
            "parse_mode": "HTML",
            "link_preview_options": {"is_disabled": False},
        }
        try:
            if self._http_client is None:
                with httpx.Client(timeout=self._timeout) as client:
                    response = client.post(url, json=payload)
            else:
                response = self._http_client.post(url, json=payload, timeout=self._timeout)
            response.raise_for_status()
            body = response.json()
            if not isinstance(body, dict) or body.get("ok") is not True:
                raise TelegramDeliveryError("Telegram rejected the message.")
        except TelegramDeliveryError:
            raise
        except (httpx.HTTPError, ValueError, TypeError):
            raise TelegramDeliveryError("Telegram message delivery failed.") from None
