"""Parse user-saved OLX result HTML without network access.

Access/compliance: this adapter reads only local files selected by the user. It
does not request OLX or Otodom, follow links, or automate browser activity.
"""

import hashlib
import re
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup, Tag

from app.enrichment_readiness.rules import normalized_fields
from app.inventory.models import InventorySeed
from app.inventory.otodom_html import _canonical_id as otodom_canonical_id
from app.inventory.otodom_html import _canonical_url as canonical_otodom_url
from app.inventory.otodom_html import _city_and_district, normalize_text
from app.models.property_listing import MarketType, PropertyListing, PropertyType

OLX_BASE_URL = "https://www.olx.pl"
CARD_SELECTORS = ('[data-cy="l-card"]', '[data-testid="l-card"]')
RENDERED_ROOMS_PATTERN = re.compile(
    r"\b(?P<rooms>\d+)\s*(?:pokoje|pokoi|pok\u00f3j|"
    r"[-\u2013\u2014\s]+pokojow(?:e|y|a|ego)|[-\u2013\u2014]?pok\.)\b",
    re.IGNORECASE,
)
AREA_PATTERN = re.compile(
    r"\b((?:\d{1,3}(?:[ \u00a0\u202f]\d{3})*|\d+)(?:[,.]\d+)?)\s*m(?:\u00b2|2)(?=\s|$|-)",
    re.IGNORECASE,
)
PRICE_PATTERN = re.compile(
    r"(?:^|\s)([\d\s\u00a0\u202f]+(?:[,.]\d{1,2})?)\s*z\u0142(?:$|\s)",
    re.IGNORECASE,
)
LOCATION_DATE_PATTERN = re.compile(
    r"^(?P<location>.+?)\s+-\s+(?:od\u015bwie\u017cono(?:\s+dnia)?\s+)?"
    r"(?:(?:dzisiaj|wczoraj)(?:\s+o\s+\d{1,2}:\d{2})?|\d{1,2}\s)",
    re.IGNORECASE,
)
STRUCTURED_ROOM_ATTRIBUTES = (
    "data-rooms",
    "data-room-count",
    "data-room_count",
    "data-number-of-rooms",
)


class OlxHtmlImportError(ValueError):
    """Raised when a local OLX snapshot cannot be read."""


@dataclass(frozen=True, slots=True)
class OlxHtmlParseResult:
    seeds: list[InventorySeed]
    cards_found: int
    duplicates: int
    failures: int
    failure_reasons: dict[str, int]


class OlxHtmlSnapshotParser:
    """Normalize only explicit OLX search-card facts."""

    def parse_file(
        self, path: str | Path, *, observed_at: datetime | None = None
    ) -> OlxHtmlParseResult:
        input_path = Path(path)
        try:
            html = input_path.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeError) as error:
            raise OlxHtmlImportError(f"Unable to read local OLX HTML: {input_path}") from error
        return self.parse_html(
            html,
            observed_at=observed_at,
            property_type=_property_type_from_path(input_path),
        )

    def parse_html(
        self,
        html: str,
        *,
        observed_at: datetime | None = None,
        property_type: PropertyType | None = None,
    ) -> OlxHtmlParseResult:
        timestamp = (observed_at or datetime.now(UTC)).astimezone(UTC)
        soup = BeautifulSoup(html, "html.parser")
        cards = soup.select(", ".join(CARD_SELECTORS))
        resolved_type = property_type or _property_type_from_document(soup)
        seeds: list[InventorySeed] = []
        seen: set[tuple[str, str]] = set()
        duplicates = failures = 0
        failure_reasons: Counter[str] = Counter()
        for card in cards:
            seed, reasons = _parse_card(card, resolved_type, timestamp)
            if seed is None:
                failures += 1
                failure_reasons.update(reasons or ("other",))
                continue
            identity = (seed.listing.source, seed.listing.source_listing_id)
            if identity in seen:
                duplicates += 1
                continue
            seen.add(identity)
            seeds.append(seed)
        return OlxHtmlParseResult(
            seeds, len(cards), duplicates, failures, dict(failure_reasons)
        )


def _parse_card(
    card: Tag, property_type: PropertyType | None, observed_at: datetime
) -> tuple[InventorySeed | None, tuple[str, ...]]:
    if property_type is None:
        return None, ("missing_property_type",)
    link = card.select_one('a[data-testid="card-title-link"][href]') or card.select_one("a[href]")
    if not isinstance(link, Tag):
        return None, ("malformed_url_or_id",)
    href = str(link.get("href", ""))
    title = normalize_text(link.get_text(" ", strip=True))
    text = normalize_text(card.get_text(" ", strip=True))
    price = _card_sale_price(card, link)
    area = _parse_area(text)
    rooms = _structured_rooms(card) or _rendered_rooms(card, link) or _title_rooms(title)
    location = _location(card)
    missing = tuple(
        reason
        for reason, value in (
            ("missing_title", title),
            ("missing_price", price),
            ("missing_area", area),
            ("missing_rooms", rooms),
            ("missing_location", location),
        )
        if value is None or value == ""
    )
    if missing:
        return None, missing
    otodom_url = canonical_otodom_url(href) if _is_otodom_href(href) else ""
    if otodom_url:
        source = "otodom"
        source_id = otodom_canonical_id(card, link, otodom_url) or _url_identity(otodom_url)
        url = otodom_url
        preserve_existing = True
    else:
        url = _canonical_olx_url(href)
        if not url:
            return None, ("malformed_url_or_id",)
        source = "olx"
        source_id = _card_id(card) or _url_identity(url)
        preserve_existing = False
    city, district = _city_and_district(location)
    if not city:
        return None, ("missing_location",)
    listing = PropertyListing.model_validate(
        {
            "source": source,
            "source_listing_id": source_id,
            "url": url,
            "title": title,
            "transaction_type": "sale",
            "property_type": property_type,
            "market_type": MarketType.UNKNOWN,
            "price_pln": price,
            "area_m2": float(area),
            "rooms": rooms,
            "city": city,
            "district": district,
            "description": location,
            **normalized_fields(title, "", observed_at.year),
            "fetched_at": observed_at,
        }
    )
    return InventorySeed(listing, observed_at, preserve_existing=preserve_existing), ()


def _canonical_olx_url(href: str) -> str:
    if not href.strip():
        return ""
    absolute = urljoin(OLX_BASE_URL, href.strip())
    parts = urlsplit(absolute)
    hostname = (parts.hostname or "").casefold()
    if parts.scheme not in {"http", "https"} or not (
        hostname == "olx.pl" or hostname.endswith(".olx.pl")
    ):
        return ""
    return urlunsplit(("https", "www.olx.pl", parts.path, "", ""))


def _is_otodom_href(href: str) -> bool:
    hostname = (urlsplit(href).hostname or "").casefold()
    return hostname == "otodom.pl" or hostname.endswith(".otodom.pl")


def _url_identity(url: str) -> str:
    return f"url-{hashlib.sha256(url.encode('utf-8')).hexdigest()[:24]}"


def _card_id(card: Tag) -> str | None:
    value = card.get("id")
    return value.strip() if isinstance(value, str) and value.strip().isdigit() else None


def _parse_price(text: str) -> int | None:
    match = PRICE_PATTERN.search(text)
    if match is None:
        return None
    value = match.group(1).replace("\u00a0", "").replace("\u202f", "")
    value = re.sub(r"\s", "", value).replace(",", ".")
    try:
        price = Decimal(value)
    except InvalidOperation:
        return None
    return int(price) if price > 0 else None


def _card_sale_price(card: Tag, title_link: Tag) -> int | None:
    """Read the price field, never currency embedded in a title or parameter.

    Older saved cards have unmarked paragraphs. Accept those only when their
    entire field is a price (optionally negotiable), with one unambiguous value.
    An explicit but invalid price field must not fall back to marketing amounts.
    """

    nodes = card.select('[data-testid="ad-price"], [data-cy="ad-price"]')
    if not nodes:
        nodes = [node for node in card.find_all(["p", "span"])
                 if node is not title_link and title_link not in node.parents
                 and not node.find_all(["p", "span"])]
    values = set()
    for node in nodes:
        text = normalize_text(node.get_text(" ", strip=True))
        text = re.sub(r"\s+do negocjacji$", "", text, flags=re.I)
        if PRICE_PATTERN.fullmatch(text) and (value := _parse_price(text)) is not None:
            values.add(value)
        elif node.get("data-testid") == "ad-price" or node.get("data-cy") == "ad-price":
            return None
    return next(iter(values)) if len(values) == 1 else None


def _parse_area(text: str) -> Decimal | None:
    match = AREA_PATTERN.search(text)
    if match is None:
        return None
    try:
        value = Decimal(re.sub(r"\s", "", match.group(1)).replace(",", "."))
        return value if value > 0 else None
    except InvalidOperation:
        return None


def _explicit_room_count(value: str) -> int | None:
    match = RENDERED_ROOMS_PATTERN.search(normalize_text(value))
    return int(match.group("rooms")) if match else None


def _structured_rooms(card: Tag) -> int | None:
    """Read only room values explicitly attached to this individual card."""

    for node in card.find_all(True):
        for attribute in STRUCTURED_ROOM_ATTRIBUTES:
            value = node.get(attribute)
            if isinstance(value, str) and value.strip().isdigit():
                rooms = int(value.strip())
                if rooms > 0:
                    return rooms
    for label in card.find_all(["dt", "th"]):
        if normalize_text(label.get_text(" ", strip=True)).casefold() != "liczba pokoi":
            continue
        value = label.find_next_sibling(["dd", "td"])
        if isinstance(value, Tag):
            rendered_value = normalize_text(value.get_text(" ", strip=True))
            rooms = (
                int(rendered_value)
                if rendered_value.isdigit() and int(rendered_value) > 0
                else _explicit_room_count(rendered_value)
            )
            if rooms is not None:
                return rooms
    return None


def _rendered_rooms(card: Tag, title_link: Tag) -> int | None:
    """Read explicit room text rendered outside the card title."""

    rendered = normalize_text(card.get_text(" ", strip=True))
    title = normalize_text(title_link.get_text(" ", strip=True))
    if title:
        rendered = rendered.replace(title, "", 1)
    return _explicit_room_count(rendered)


def _title_rooms(title: str) -> int | None:
    """Accept only unambiguous room phrases from an individual listing title."""

    return _explicit_room_count(title)


def _location(card: Tag) -> str | None:
    for node in card.find_all(["p", "span"], recursive=True):
        value = normalize_text(node.get_text(" ", strip=True))
        match = LOCATION_DATE_PATTERN.match(value)
        if match is not None:
            return normalize_text(match.group("location"))
    return None


def _property_type_from_path(path: Path) -> PropertyType | None:
    name = path.name.casefold()
    if "mieszkania" in name:
        return PropertyType.APARTMENT
    if "domy" in name:
        return PropertyType.HOUSE
    return None


def _property_type_from_document(soup: BeautifulSoup) -> PropertyType | None:
    canonical = soup.select_one('link[rel="canonical"][href]')
    href = str(canonical.get("href", "")) if isinstance(canonical, Tag) else ""
    path = urlsplit(href).path.casefold()
    if "/mieszkania/" in path:
        return PropertyType.APARTMENT
    if "/domy/" in path:
        return PropertyType.HOUSE
    return None
