"""Defensive Gmail payload and MIME normalization."""

import base64
import binascii
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

from app.gmail.models import NormalizedEmail


def normalize_gmail_message(message: dict[str, Any]) -> NormalizedEmail:
    """Convert one Gmail API message dictionary into a stable internal model."""

    payload = message.get("payload")
    if not isinstance(payload, dict):
        payload = {}
    headers = _extract_headers(payload.get("headers"))
    text_parts: list[str] = []
    html_parts: list[str] = []
    _collect_bodies(payload, text_parts, html_parts)

    return NormalizedEmail(
        message_id=str(message.get("id", "")),
        thread_id=_optional_string(message.get("threadId")),
        subject=headers.get("subject"),
        sender=headers.get("from"),
        recipient=headers.get("to"),
        sent_at=_extract_timestamp(headers.get("date"), message.get("internalDate")),
        text_body="\n".join(text_parts) or None,
        html_body="\n".join(html_parts) or None,
        snippet=_optional_string(message.get("snippet")),
    )


def _extract_headers(raw_headers: Any) -> dict[str, str]:
    if not isinstance(raw_headers, list):
        return {}
    headers: dict[str, str] = {}
    for header in raw_headers:
        if not isinstance(header, dict):
            continue
        name = header.get("name")
        value = header.get("value")
        if isinstance(name, str) and isinstance(value, str):
            headers[name.casefold()] = value
    return headers


def _collect_bodies(
    part: dict[str, Any], text_parts: list[str], html_parts: list[str]
) -> None:
    filename = part.get("filename")
    if isinstance(filename, str) and filename:
        return

    nested_parts = part.get("parts")
    if isinstance(nested_parts, list):
        for nested in nested_parts:
            if isinstance(nested, dict):
                _collect_bodies(nested, text_parts, html_parts)

    mime_type = part.get("mimeType")
    body = part.get("body")
    if not isinstance(body, dict) or body.get("attachmentId"):
        return
    decoded = _decode_body(body.get("data"))
    if decoded is None:
        return
    if mime_type == "text/plain":
        text_parts.append(decoded)
    elif mime_type == "text/html":
        html_parts.append(decoded)


def _decode_body(encoded: Any) -> str | None:
    if not isinstance(encoded, str) or not encoded:
        return None
    try:
        padding = "=" * (-len(encoded) % 4)
        return base64.urlsafe_b64decode(encoded + padding).decode("utf-8", errors="replace")
    except (binascii.Error, ValueError):
        return None


def _extract_timestamp(date_header: str | None, internal_date: Any) -> datetime | None:
    if date_header:
        try:
            parsed = parsedate_to_datetime(date_header)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=UTC)
            return parsed.astimezone(UTC)
        except (TypeError, ValueError, OverflowError):
            pass
    try:
        return datetime.fromtimestamp(int(internal_date) / 1000, tz=UTC)
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _optional_string(value: Any) -> str | None:
    return value if isinstance(value, str) else None

