"""Lazy Telegram configuration loaded only when notifications are used."""

import os
from collections.abc import Mapping
from dataclasses import dataclass

from dotenv import load_dotenv


class TelegramConfigurationError(ValueError):
    """Raised when required Telegram configuration is unavailable."""


@dataclass(frozen=True, slots=True)
class TelegramSettings:
    """Credentials and destination for outbound Telegram messages."""

    bot_token: str
    chat_id: str
    allowed_user_id: int | None = None

    @classmethod
    def from_environment(
        cls,
        *,
        environment: Mapping[str, str] | None = None,
        load_env_file: bool = True,
    ) -> TelegramSettings:
        """Load settings on demand without exposing credential values."""

        if environment is None:
            if load_env_file:
                load_dotenv(override=False)
            environment = os.environ

        bot_token = environment.get("TELEGRAM_BOT_TOKEN", "").strip()
        chat_id = environment.get("TELEGRAM_CHAT_ID", "").strip()
        if not bot_token:
            raise TelegramConfigurationError("TELEGRAM_BOT_TOKEN is required.")
        if not chat_id:
            raise TelegramConfigurationError("TELEGRAM_CHAT_ID is required.")
        raw_allowed_user_id = environment.get("TELEGRAM_ALLOWED_USER_ID", "").strip()
        if not raw_allowed_user_id:
            return cls(bot_token=bot_token, chat_id=chat_id)
        try:
            allowed_user_id = int(raw_allowed_user_id)
        except ValueError as error:
            raise TelegramConfigurationError(
                "TELEGRAM_ALLOWED_USER_ID must be an integer."
            ) from error
        if allowed_user_id <= 0:
            raise TelegramConfigurationError(
                "TELEGRAM_ALLOWED_USER_ID must be a positive integer."
            )
        return cls(
            bot_token=bot_token,
            chat_id=chat_id,
            allowed_user_id=allowed_user_id,
        )

    def require_allowed_user_id(self) -> int:
        """Return the private control user ID or fail without exposing credentials."""

        if self.allowed_user_id is None:
            raise TelegramConfigurationError("TELEGRAM_ALLOWED_USER_ID is required.")
        return self.allowed_user_id
