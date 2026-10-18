"""Local-only parsing helpers shared by authorized portal alert emails."""
# ruff: noqa: E501

import base64
import copy
import re
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from email.utils import parseaddr
from urllib.parse import urlsplit, urlunsplit

from bs4 import BeautifulSoup, Tag

from app.enrichment_readiness.rules import normalized_fields
from app.gmail.models import NormalizedEmail
from app.models.property_listing import PropertyListing, PropertyType
from app.normalize import extract_alert_facts
from app.normalize.location import street_from_field

SPACE_PATTERN = re.compile(r"[\s\u00a0\u202f]+")
PRICE_PATTERN = re.compile(
    r"(?<!\d)(\d(?:[\d\s\u00a0\u202f]*\d)?)\s*z\u0142", re.IGNORECASE
)
AREA_PATTERN = re.compile(r"(\d+(?:[.,]\d+)?)\s*m(?:2|\u00b2)", re.IGNORECASE)
ROOMS_PATTERN = re.compile(
    r"(?:(\d+)\s*poko(?:i|je)|liczba\s+pokoi\s*:\s*(\d+))", re.IGNORECASE
)
FLOOR_PATTERN = re.compile(
    r"(?:pi\u0119tro\s*:\s*(\d+)\s*/\s*(\d+)|(\d+)\s*pi\u0119tro?)",
    re.IGNORECASE,
)
YEAR_PATTERN = re.compile(r"rok\s+budowy\s*:\s*(\d{4})", re.IGNORECASE)


def offer_text(card: Tag) -> str:
    """Keep offer block boundaries and inline label/value pairs for evidence.

    Work on a copy: identity/core parsing keeps the original authorized card.
    Separate price and description blocks so a property price is not a garage quote.
    """
    bounded = copy.deepcopy(card)
    for node in bounded.select("script, style, nav, footer, header, aside, template"):
        node.decompose()
    for node in bounded.select("p, div, li, tr, dl, h1, h2, h3, section, br"):
        node.insert_before("\n")
        node.append("\n")
    return bounded.get_text(" ", strip=False)


def sender_is(email: NormalizedEmail, address: str) -> bool:
    """Compare the parsed sender mailbox, not display-name text."""

    _, sender = parseaddr(email.sender or "")
    return sender.casefold() == address.casefold()


def decode_tracking_url(url: str, expected_host: str) -> str | None:
    """Decode a local Sailthru-style URL segment; never follow a redirect."""

    for segment in urlsplit(url).path.split("/"):
        if len(segment) < 16:
            continue
        try:
            decoded = base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4))
            candidate = decoded.decode("utf-8")
        except (UnicodeDecodeError, ValueError):
            continue
        parsed = urlsplit(candidate)
        if parsed.scheme == "https" and parsed.hostname and parsed.hostname.casefold().endswith(expected_host):
            return canonical_url(candidate)
    parsed = urlsplit(url)
    if parsed.scheme == "https" and parsed.hostname and parsed.hostname.casefold().endswith(expected_host):
        return canonical_url(url)
    return None


def canonical_url(url: str) -> str:
    """Retain only the canonical HTTPS origin and path."""

    parsed = urlsplit(url)
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))


def card_for_link(link: Tag) -> Tag | None:
    """Find a nearest card whose text includes a listing price, within this card only."""

    for parent in link.parents:
        if not isinstance(parent, Tag) or parent.name in {"body", "html"}:
            break
        if parse_price(parent.get_text(" ", strip=True)) is not None:
            return parent
    return None


def parse_price(text: str) -> int | None:
    match = PRICE_PATTERN.search(text)
    if match is None:
        return None
    digits = SPACE_PATTERN.sub("", match.group(1))
    return int(digits) if digits else None


def parse_area(text: str) -> float | None:
    match = AREA_PATTERN.search(text)
    if match is None:
        return None
    try:
        value = Decimal(match.group(1).replace(",", "."))
    except InvalidOperation:
        return None
    return float(value) if value > 0 else None


def parse_rooms(text: str) -> int | None:
    match = ROOMS_PATTERN.search(text)
    if match is None:
        return None
    value = int(match.group(1) or match.group(2))
    return value if value > 0 else None


def parse_floor(text: str) -> tuple[int | None, int | None]:
    match = FLOOR_PATTERN.search(text)
    if match is None:
        return None, None
    floor = match.group(1) or match.group(3)
    return int(floor), int(match.group(2)) if match.group(2) else None


def parse_year(text: str) -> int | None:
    match = YEAR_PATTERN.search(text)
    return int(match.group(1)) if match else None


def card_links(soup: BeautifulSoup, host: str) -> list[tuple[Tag, str]]:
    """Return one listing candidate per canonical target without redirect requests."""

    candidates: list[tuple[Tag, str]] = []
    seen: set[str] = set()
    for link in soup.find_all("a", href=True):
        target = decode_tracking_url(link["href"], host)
        if target is None or target in seen:
            continue
        card = card_for_link(link)
        if card is None:
            continue
        seen.add(target)
        candidates.append((card, target))
    return candidates


def listing_from_card(
    *,
    source: str,
    source_listing_id: str,
    url: str,
    property_type: PropertyType,
    title: str,
    location: str,
    card_text: str,
    email: NormalizedEmail,
    street_fields: tuple[str, ...] = (),
    card: Tag | None = None,
) -> PropertyListing | None:
    """Build only complete shared-model listings; never fabricate missing facts."""

    price = parse_price(card_text)
    area = parse_area(card_text)
    rooms = parse_rooms(card_text)
    if not title or not location or price is None or area is None or rooms is None:
        return None
    components = [part.strip() for part in location.split(",") if part.strip()]
    city = "Krak\u00f3w" if "krakow" in url.casefold() else components[0]
    voivodeships = {"ma\u0142opolskie", "mazowieckie", "\u015bl\u0105skie"}
    district = None
    if city == "Krak\u00f3w":
        candidates = [item for item in components if item.casefold() not in voivodeships]
        candidates = [item for item in candidates if item.casefold() != city.casefold()]
        district = candidates[-1] if candidates else None
    floor, total_floors = parse_floor(card_text)
    facts = extract_alert_facts(f"{title} {card_text}")
    evidence_text = offer_text(card) if card is not None else card_text
    optional = normalized_fields(title, evidence_text, (email.sent_at or datetime.now(UTC)).year)
    # Location and title are separate source fields. Whole-card text repeats
    # the title and appends locality/price/parameters, so it is not an address.
    streets = {value for field in (location, title, *street_fields)
               if (value := street_from_field(field))}
    street = next(iter(streets)) if len(streets) == 1 else None
    listing_data = {
        "source": source,
        "source_listing_id": source_listing_id,
        "url": url,
        "title": title,
        "transaction_type": "sale",
        "property_type": property_type,
        "market_type": "unknown",
        "price_pln": price,
        "area_m2": area,
        "rooms": rooms,
        "city": city,
        "district": district,
        "description": f"{location}\n{evidence_text}",
        "street": street,
        "floor": floor,
        "total_floors": total_floors,
        **optional,
        "has_garden": facts.garden,
        "has_balcony": facts.balcony,
        "has_terrace": facts.terrace,
    }
    if email.sent_at is not None:
        listing_data["fetched_at"] = email.sent_at
    return PropertyListing.model_validate(listing_data)
