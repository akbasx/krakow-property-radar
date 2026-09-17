"""Parse property cards contained in authorized Otodom saved-search emails."""

import hashlib
import re
import unicodedata
from decimal import Decimal, InvalidOperation
from email.utils import parseaddr

from bs4 import BeautifulSoup, Tag

from app.gmail.models import NormalizedEmail
from app.models.property_listing import PropertyListing, PropertyType

OTODOM_ALERT_ADDRESS = "zapisane-wyszukiwania@alerts.otodom.pl"
CTA_TEXT = "zobacz ogłoszenie"
SPACE_PATTERN = re.compile(r"[\s\u00a0\u202f]+")
PRICE_PATTERN = re.compile(r"^([\d\s\u00a0\u202f]+)\s*zł$", re.IGNORECASE)
AREA_PATTERN = re.compile(r"^([\d\s\u00a0\u202f]+(?:,\d+)?)\s*m²$", re.IGNORECASE)
ROOMS_PATTERN = re.compile(r"^(\d+)\s+poko(?:i|je|j)$", re.IGNORECASE)


class OtodomEmailParser:
    """Normalize listings embedded in Otodom saved-search alert HTML."""

    def can_parse(self, email: NormalizedEmail) -> bool:
        _, sender_address = parseaddr(email.sender or "")
        if sender_address.casefold() != OTODOM_ALERT_ADDRESS:
            return False
        return self._property_type(email.subject) is not None and self._is_sale(email.subject)

    def parse(self, email: NormalizedEmail) -> list[PropertyListing]:
        if not self.can_parse(email) or not email.html_body:
            return []
        property_type = self._property_type(email.subject)
        if property_type is None:
            return []

        soup = BeautifulSoup(email.html_body, "html.parser")
        listings: list[PropertyListing] = []
        seen_identities: set[str] = set()
        for link in soup.find_all("a", href=True):
            if _normalized_text(link.get_text(" ", strip=True)).casefold() != CTA_TEXT:
                continue
            card = _find_listing_card(link)
            if card is None:
                continue
            listing = _parse_card(card, link["href"], property_type, email)
            if listing is None or listing.source_listing_id in seen_identities:
                continue
            seen_identities.add(listing.source_listing_id)
            listings.append(listing)
        return listings

    @staticmethod
    def _property_type(subject: str | None) -> PropertyType | None:
        normalized = _normalized_text(subject or "").casefold()
        if "mieszkania" in normalized:
            return PropertyType.APARTMENT
        if "domy" in normalized:
            return PropertyType.HOUSE
        return None

    @staticmethod
    def _is_sale(subject: str | None) -> bool:
        return "na sprzedaż" in _normalized_text(subject or "").casefold()


def _find_listing_card(link: Tag) -> Tag | None:
    for parent in link.parents:
        if not isinstance(parent, Tag) or parent.name in {"body", "html"}:
            break
        if parent.find("h2") is None:
            continue
        texts = [
            _normalized_text(span.get_text(" ", strip=True))
            for span in parent.find_all("span")
        ]
        if any(_parse_price(text) is not None for text in texts) and any(
            _parse_area(text) is not None for text in texts
        ):
            return parent
    return None


def _parse_card(
    card: Tag,
    url: str,
    property_type: PropertyType,
    email: NormalizedEmail,
) -> PropertyListing | None:
    heading = card.find("h2")
    if heading is None:
        return None
    title = _normalized_text(heading.get_text(" ", strip=True))
    location = _extract_location(card)
    span_texts = [
        _normalized_text(span.get_text(" ", strip=True)) for span in card.find_all("span")
    ]
    price = next((value for text in span_texts if (value := _parse_price(text)) is not None), None)
    area = next((value for text in span_texts if (value := _parse_area(text)) is not None), None)
    rooms = next((value for text in span_texts if (value := _parse_rooms(text)) is not None), None)
    if not title or not location or price is None or area is None or rooms is None or not url:
        return None

    city = _infer_city(location)
    if not city:
        return None
    identity = _fallback_identity(property_type, title, location, area, rooms)
    listing_data = {
        "source": "otodom",
        "source_listing_id": identity,
        "url": url,
        "title": title,
        "transaction_type": "sale",
        "property_type": property_type,
        "market_type": "unknown",
        "price_pln": price,
        "area_m2": float(area),
        "rooms": rooms,
        "city": city,
        "description": location,
        "has_parking": None,
        "has_garden": None,
        "has_balcony": None,
        "has_terrace": None,
    }
    if email.sent_at is not None:
        listing_data["fetched_at"] = email.sent_at
    return PropertyListing.model_validate(listing_data)


def _extract_location(card: Tag) -> str | None:
    paragraphs = [
        _normalized_text(paragraph.get_text(" ", strip=True)) for paragraph in card.find_all("p")
    ]
    return next((text for text in paragraphs if text and "," in text), None)


def _infer_city(location: str) -> str:
    components = [_normalized_text(component) for component in location.split(",")]
    explicit_krakow = next(
        (component for component in components if component.casefold() == "kraków"), None
    )
    return explicit_krakow or components[0]


def _parse_price(text: str) -> int | None:
    match = PRICE_PATTERN.fullmatch(text)
    if match is None:
        return None
    digits = SPACE_PATTERN.sub("", match.group(1))
    return int(digits) if digits else None


def _parse_area(text: str) -> Decimal | None:
    match = AREA_PATTERN.fullmatch(text)
    if match is None:
        return None
    normalized = SPACE_PATTERN.sub("", match.group(1)).replace(",", ".")
    try:
        value = Decimal(normalized)
        return value if value > 0 else None
    except InvalidOperation:
        return None


def _parse_rooms(text: str) -> int | None:
    match = ROOMS_PATTERN.fullmatch(text)
    if match is None:
        return None
    rooms = int(match.group(1))
    return rooms if rooms > 0 else None


def _fallback_identity(
    property_type: PropertyType,
    title: str,
    location: str,
    area: Decimal,
    rooms: int,
) -> str:
    stable_fields = [
        "otodom",
        property_type.value,
        _identity_text(title),
        _identity_text(location),
        format(area.normalize(), "f"),
        str(rooms),
    ]
    digest = hashlib.sha256("\x1f".join(stable_fields).encode()).hexdigest()
    return f"fallback-{digest[:24]}"


def _normalized_text(value: str) -> str:
    return SPACE_PATTERN.sub(" ", unicodedata.normalize("NFC", value)).strip()


def _identity_text(value: str) -> str:
    return _normalized_text(value).casefold()
