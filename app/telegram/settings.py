"""Lazy Telegram configuration loaded only when notifications are used."""

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass

from dotenv import load_dotenv

from app.recommendations.decisions import validate_buyer_id


class TelegramConfigurationError(ValueError):
    """Raised when required Telegram configuration is unavailable."""


@dataclass(frozen=True, slots=True)
class BuyerSettings:
    """Non-secret buyer configuration, also usable by local reports without a bot token."""

    allowed_user_ids: tuple[int, ...] = ()
    primary_buyer_id: int | None = None
    display_labels: tuple[tuple[int, str], ...] = ()
    legacy_user_id: int | None = None
    shared_mode_requested: bool = False

    @classmethod
    def from_environment(
        cls,
        *,
        environment: Mapping[str, str] | None = None,
        load_env_file: bool = True,
    ) -> BuyerSettings:
        if environment is None:
            if load_env_file:
                load_dotenv(override=False)
            environment = os.environ

        def parse_id(raw: str, key: str) -> int:
            try:
                if not raw.isascii() or not raw.isdecimal():
                    raise ValueError
                return validate_buyer_id(int(raw))
            except ValueError:
                raise TelegramConfigurationError(
                    f"{key} must contain positive integer IDs."
                ) from None

        old = environment.get("TELEGRAM_ALLOWED_USER_ID", "").strip()
        legacy = parse_id(old, "TELEGRAM_ALLOWED_USER_ID") if old else None
        raw_ids = environment.get("TELEGRAM_ALLOWED_USER_IDS", "").strip()
        ids = (
            tuple(
                sorted(
                    {parse_id(i.strip(), "TELEGRAM_ALLOWED_USER_IDS") for i in raw_ids.split(",")}
                )
            )
            if raw_ids
            else ()
        )
        if legacy is not None:
            if ids and legacy not in ids:
                raise TelegramConfigurationError(
                    "TELEGRAM_ALLOWED_USER_ID must be included in TELEGRAM_ALLOWED_USER_IDS."
                )
            ids = ids or (legacy,)
        raw_primary = environment.get("TELEGRAM_PRIMARY_BUYER_ID", "").strip()
        primary = (
            parse_id(raw_primary, "TELEGRAM_PRIMARY_BUYER_ID")
            if raw_primary
            else (legacy if legacy is not None else ids[0] if len(ids) == 1 else None)
        )
        if primary is not None and primary not in ids:
            raise TelegramConfigurationError("TELEGRAM_PRIMARY_BUYER_ID must be an allowed buyer.")
        raw_labels = environment.get("TELEGRAM_BUYER_LABELS", "").strip()
        labels = {}
        if raw_labels:
            try:
                supplied = json.loads(raw_labels)
                if not isinstance(supplied, dict):
                    raise ValueError
                for key, label in supplied.items():
                    buyer = parse_id(key, "TELEGRAM_BUYER_LABELS")
                    if buyer not in ids or not isinstance(label, str):
                        raise ValueError
                    label = label.strip()
                    if not 1 <= len(label) <= 24 or any(ord(c) < 32 for c in label):
                        raise ValueError
                    labels[buyer] = label
                if len(set(labels.values())) != len(labels):
                    raise ValueError
            except ValueError, TypeError:
                raise TelegramConfigurationError(
                    "TELEGRAM_BUYER_LABELS must map allowed IDs to unique labels (1-24 characters)."
                ) from None
        return cls(
            ids, primary, tuple(sorted(labels.items())), legacy,
            shared_mode_requested=bool(raw_ids or raw_primary or raw_labels),
        )

    def require_allowed_user_ids(self) -> tuple[int, ...]:
        if not self.allowed_user_ids:
            raise TelegramConfigurationError(
                "TELEGRAM_ALLOWED_USER_IDS or TELEGRAM_ALLOWED_USER_ID is required."
            )
        return self.allowed_user_ids


@dataclass(frozen=True, slots=True)
class TelegramSettings:
    """Credentials and destination for outbound Telegram messages."""

    bot_token: str
    chat_id: str
    allowed_user_id: int | None = None
    allowed_user_ids: tuple[int, ...] = ()
    primary_buyer_id: int | None = None
    buyer_labels: tuple[tuple[int, str], ...] = ()
    shared_mode_requested: bool = False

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
        buyers = BuyerSettings.from_environment(environment=environment)
        return cls(
            bot_token=bot_token,
            chat_id=chat_id,
            allowed_user_id=buyers.legacy_user_id,
            allowed_user_ids=buyers.allowed_user_ids,
            primary_buyer_id=buyers.primary_buyer_id,
            buyer_labels=buyers.display_labels,
            shared_mode_requested=buyers.shared_mode_requested,
        )

    def require_allowed_user_ids(self) -> tuple[int, ...]:
        return BuyerSettings(
            self.allowed_user_ids or ((self.allowed_user_id,) if self.allowed_user_id else ())
        ).require_allowed_user_ids()

    def require_allowed_user_id(self) -> int:
        """Return the private control user ID or fail without exposing credentials."""

        if self.allowed_user_id is None:
            raise TelegramConfigurationError("TELEGRAM_ALLOWED_USER_ID is required.")
        return self.allowed_user_id
