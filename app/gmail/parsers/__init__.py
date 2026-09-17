"""Independent email parser interfaces and registered implementations."""
# ruff: noqa: E501

from typing import Protocol

from app.gmail.models import NormalizedEmail
from app.gmail.parsers.gratka import GratkaEmailParser
from app.gmail.parsers.morizon import MorizonEmailParser
from app.gmail.parsers.nieruchomosci_online import NieruchomosciOnlineEmailParser
from app.gmail.parsers.otodom import OtodomEmailParser
from app.models.property_listing import PropertyListing


class EmailParser(Protocol):
    """Convert recognized normalized emails into normalized property listings."""

    def can_parse(self, email: NormalizedEmail) -> bool:
        """Return whether this parser recognizes the email."""
        ...

    def parse(self, email: NormalizedEmail) -> list[PropertyListing]:
        """Return zero or more normalized listings from the email."""
        ...


class DemoEmailParser:
    """Recognize explicit demo messages for deterministic tests only."""

    subject_marker = "[PROPERTY-DEMO]"

    def can_parse(self, email: NormalizedEmail) -> bool:
        return email.subject is not None and self.subject_marker in email.subject

    def parse(self, email: NormalizedEmail) -> list[PropertyListing]:
        if not self.can_parse(email):
            return []
        return [
            PropertyListing.model_validate(
                {
                    "source": "gmail_demo",
                    "source_listing_id": email.message_id,
                    "url": f"https://example.invalid/email-listing/{email.message_id}",
                    "title": email.subject or "Demo property",
                    "transaction_type": "sale",
                    "property_type": "apartment",
                    "market_type": "secondary",
                    "price_pln": 899_000,
                    "area_m2": 68.0,
                    "rooms": 3,
                    "city": "Kraków",
                    "district": "Dębniki",
                    "has_parking": True,
                }
            )
        ]


def default_email_parsers() -> list[EmailParser]:
    """Return production parsers in deterministic selection order."""

    return [OtodomEmailParser(), GratkaEmailParser(), MorizonEmailParser(), NieruchomosciOnlineEmailParser()]


__all__ = [
    "DemoEmailParser",
    "EmailParser",
    "GratkaEmailParser",
    "MorizonEmailParser",
    "NieruchomosciOnlineEmailParser",
    "OtodomEmailParser",
    "default_email_parsers",
]
