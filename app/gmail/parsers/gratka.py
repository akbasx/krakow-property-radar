"""Parse authorized Gratka saved-search alert cards without web access."""
# ruff: noqa: E501

import re

from bs4 import BeautifulSoup

from app.gmail.models import NormalizedEmail
from app.gmail.parsers.portal_alerts import card_links, listing_from_card, parse_price, sender_is
from app.models.property_listing import PropertyListing, PropertyType

GRATKA_ALERT_ADDRESS = "powiadomienia@gratka.pl"
_IDENTITY = re.compile(r"/ob/(\d+)(?:/|$)")


class GratkaEmailParser:
    def can_parse(self, email: NormalizedEmail) -> bool:
        return sender_is(email, GRATKA_ALERT_ADDRESS) and "odkryj" in (email.subject or "").casefold()

    def parse(self, email: NormalizedEmail) -> list[PropertyListing]:
        if not self.can_parse(email) or not email.html_body:
            return []
        listings = []
        for card, url in card_links(BeautifulSoup(email.html_body, "html.parser"), "gratka.pl"):
            identity = _IDENTITY.search(url)
            if identity is None:
                continue
            title, location = _title_and_location(card, url)
            property_type = PropertyType.APARTMENT if "/mieszkanie" in url else PropertyType.HOUSE if "/dom" in url else None
            if property_type is None:
                continue
            street_fields = tuple(link.get_text(" ", strip=True)
                                  for link in card.find_all("a", href=True)
                                  if "/ob/" in link["href"] or "link.gratka.pl" in link["href"])
            listing = listing_from_card(source="gratka", source_listing_id=identity.group(1), url=url, property_type=property_type, title=title, location=location, card_text=card.get_text(" ", strip=True), email=email, street_fields=street_fields, card=card)
            if listing is not None:
                listings.append(listing)
        return listings


def _title_and_location(card, url: str) -> tuple[str, str]:
    links = [link.get_text(" ", strip=True) for link in card.find_all("a", href=True) if "/ob/" in link.get("href", "") or "link.gratka.pl" in link.get("href", "")]
    links = [item for item in links if item]
    title = next((item for item in links if parse_price(item) is None and not item.casefold().startswith("os.")), "")
    location = next((item for item in links if "," in item), "")
    return title, location
