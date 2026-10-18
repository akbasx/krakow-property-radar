"""Parse authorized Nieruchomosci-online alert cards without portal access."""
# ruff: noqa: E501

import re

from bs4 import BeautifulSoup

from app.gmail.models import NormalizedEmail
from app.gmail.parsers.nieruchomosci_online_urls import (
    canonical_nieruchomosci_url,
    nieruchomosci_identity,
    nieruchomosci_property_type,
)
from app.gmail.parsers.portal_alerts import listing_from_card, sender_is
from app.models.property_listing import PropertyListing

NIERUCHOMOSCI_ONLINE_ALERT_ADDRESS = "support@nieruchomosci-online.pl"


class NieruchomosciOnlineEmailParser:
    def can_parse(self, email: NormalizedEmail) -> bool:
        subject = (email.subject or "").casefold()
        return sender_is(email, NIERUCHOMOSCI_ONLINE_ALERT_ADDRESS) and "now" in subject and "og\u0142osze" in subject

    def parse(self, email: NormalizedEmail) -> list[PropertyListing]:
        if not self.can_parse(email) or not email.html_body:
            return []
        soup = BeautifulSoup(email.html_body, "html.parser")
        listings = []
        seen: set[str] = set()
        for link in soup.find_all("a", href=True):
            url = canonical_nieruchomosci_url(link["href"])
            if url is None:
                continue
            identity = nieruchomosci_identity(url)
            if identity in seen:
                continue
            card = _card_for_link(link)
            if card is None:
                continue
            property_type = nieruchomosci_property_type(url)
            if property_type is None:
                continue
            title = next(
                (
                    candidate.get_text(" ", strip=True)
                    for candidate in card.find_all("a", href=True)
                    if (target := canonical_nieruchomosci_url(candidate["href"]))
                    and nieruchomosci_identity(target) == identity
                    and candidate.get_text(" ", strip=True)
                ),
                "",
            )
            location = _location(card)
            street_fields = tuple(candidate.get_text(" ", strip=True)
                                  for candidate in card.find_all("a", href=True)
                                  if (target := canonical_nieruchomosci_url(candidate["href"]))
                                  and nieruchomosci_identity(target) == identity)
            listing = listing_from_card(source="nieruchomosci_online", source_listing_id=identity, url=url, property_type=property_type, title=title, location=location, card_text=card.get_text(" ", strip=True), email=email, street_fields=street_fields, card=card)
            if listing is not None:
                seen.add(identity)
                listings.append(listing)
        return listings


def _card_for_link(link):
    for parent in link.parents:
        if getattr(parent, "name", None) in {"body", "html"}:
            break
        text = parent.get_text(" ", strip=True)
        if "z\u0142" in text and ("m\u00b2" in text or "m2" in text):
            return parent
    return None


def _location(card) -> str:
    for element in card.find_all(["a", "p", "div", "span"]):
        text = element.get_text(" ", strip=True)
        if re.fullmatch(r"[^,]+,\s*ma\u0142opolskie", text, re.IGNORECASE):
            return text
    return ""
