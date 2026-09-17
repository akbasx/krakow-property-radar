"""Shared Otodom normalization for authorized email and local-file inputs.

This module performs no network access. Source-specific callers must provide content
obtained through an approved channel, such as saved-search email or a user-saved file.
"""

import hashlib
import re
import unicodedata
from decimal import Decimal

from app.models.property_listing import PropertyType

SPACE_PATTERN = re.compile(r"[\s\u00a0\u202f]+")


def normalize_text(value: str) -> str:
    """Normalize Unicode and whitespace without changing Polish characters."""

    return SPACE_PATTERN.sub(" ", unicodedata.normalize("NFC", value)).strip()


def build_otodom_fallback_identity(
    property_type: PropertyType,
    title: str,
    location: str,
    area: Decimal,
    rooms: int,
) -> str:
    """Build the existing price-independent fallback listing identity."""

    stable_fields = [
        "otodom",
        property_type.value,
        normalize_text(title).casefold(),
        normalize_text(location).casefold(),
        format(area.normalize(), "f"),
        str(rooms),
    ]
    digest = hashlib.sha256("\x1f".join(stable_fields).encode()).hexdigest()
    return f"fallback-{digest[:24]}"
