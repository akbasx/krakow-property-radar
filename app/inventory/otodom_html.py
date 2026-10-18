"""Parse user-saved Otodom result HTML without network access.

Access/compliance: input must be a local file saved manually by the user. This adapter
does not request Otodom, follow links, resolve tracking URLs, or paginate.
"""

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup, Tag

from app.enrichment_readiness.rules import normalized_fields
from app.inventory.models import InventorySeed
from app.location_classification import canonical_city
from app.models.property_listing import MarketType, PropertyListing, PropertyType
from app.sources.otodom import build_otodom_fallback_identity, normalize_text

OTODOM_BASE_URL = "https://www.otodom.pl"
CARD_SELECTORS = (
    '[data-cy="listing-item"]',
    '[data-testid="listing-item"]',
    "article[data-listing-id]",
    "article[data-id]",
    "article",
)
TITLE_SELECTORS = (
    '[data-cy="listing-item-title"]',
    '[data-testid="listing-item-title"]',
    "h2",
    "h3",
)
LOCATION_SELECTORS = (
    '[data-cy="advert-card-address"]',
    '[data-cy="listing-item-location"]',
    '[data-testid="listing-item-location"]',
    '[data-cy="location-label"]',
)
PRICE_PATTERN = re.compile(r"^([\d\s\u00a0\u202f]+)\s*zł$", re.IGNORECASE)
AREA_PATTERN = re.compile(
    r"([\d\s\u00a0\u202f]+(?:[,.]\d+)?)\s*m²", re.IGNORECASE
)
ROOMS_PATTERN = re.compile(r"(\d+)\s*(?:pokój|pokoje|pokoi)", re.IGNORECASE)
URL_ID_PATTERN = re.compile(r"-(ID[A-Za-z0-9]+)(?:\.html)?(?:$|[?#])")
REGION_NAMES = {"małopolskie", "województwo małopolskie"}
COUNTY_NAMES = {"krakowski", "myślenicki", "proszowicki", "wielicki"}
STREET_PREFIXES = ("al. ", "aleja ", "os. ", "ul. ", "ulica ")


class OtodomHtmlImportError(ValueError):
    """Raised when a local HTML snapshot cannot be read."""


@dataclass(frozen=True, slots=True)
class OtodomHtmlParseResult:
    seeds: list[InventorySeed]
    cards_found: int
    duplicates: int
    failures: int


class OtodomHtmlSnapshotParser:
    """Normalize explicit facts from local result cards."""

    def __init__(
        self,
        *,
        property_type: PropertyType | None = None,
        transaction_type: str | None = None,
    ) -> None:
        self.property_type = property_type
        self.transaction_type = transaction_type

    def parse_file(
        self, path: str | Path, *, observed_at: datetime | None = None
    ) -> OtodomHtmlParseResult:
        input_path = Path(path)
        try:
            html = input_path.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeError) as error:
            raise OtodomHtmlImportError(
                f"Unable to read local Otodom HTML: {input_path}"
            ) from error
        return self.parse_html(html, observed_at=observed_at)

    def parse_html(
        self, html: str, *, observed_at: datetime | None = None
    ) -> OtodomHtmlParseResult:
        timestamp = (observed_at or datetime.now(UTC)).astimezone(UTC)
        soup = BeautifulSoup(html, "html.parser")
        property_type = self.property_type or _document_property_type(soup)
        transaction_type = self.transaction_type or _document_transaction_type(soup)
        cards = _find_cards(soup)
        descriptions = _saved_descriptions(soup)
        seeds: list[InventorySeed] = []
        seen: set[str] = set()
        duplicates = failures = 0
        for card in cards:
            listing = _parse_card(
                card,
                property_type=property_type,
                transaction_type=transaction_type,
                observed_at=timestamp,
                descriptions=descriptions,
            )
            if listing is None:
                failures += 1
                continue
            if listing.source_listing_id in seen:
                duplicates += 1
                continue
            seen.add(listing.source_listing_id)
            fallback_id = build_otodom_fallback_identity(
                listing.property_type,
                listing.title,
                _location(card),
                Decimal(str(listing.area_m2)),
                listing.rooms,
            )
            alternate_ids = (
                (fallback_id,) if fallback_id != listing.source_listing_id else ()
            )
            seeds.append(
                InventorySeed(
                    listing=listing,
                    last_seen_at=timestamp,
                    alternate_source_listing_ids=alternate_ids,
                )
            )
        return OtodomHtmlParseResult(seeds, len(cards), duplicates, failures)


def _find_cards(soup: BeautifulSoup) -> list[Tag]:
    cards: list[Tag] = []
    seen_objects: set[int] = set()
    for selector in CARD_SELECTORS:
        matches = soup.select(selector)
        for card in matches:
            identity = id(card)
            if identity not in seen_objects:
                seen_objects.add(identity)
                cards.append(card)
        if matches and selector != "article":
            break
    return cards


def _parse_card(
    card: Tag,
    *,
    property_type: PropertyType | None,
    transaction_type: str | None,
    observed_at: datetime,
    descriptions: dict | None = None,
) -> PropertyListing | None:
    explicit_property_type = _property_type_value(
        card.get("data-property-type") or card.get("data-estate-type")
    )
    resolved_property_type = explicit_property_type or property_type
    explicit_transaction = _transaction_value(card.get("data-transaction-type"))
    resolved_transaction = explicit_transaction or transaction_type
    if resolved_property_type is None or resolved_transaction != "sale":
        return None

    link = _listing_link(card)
    title_node = next(
        (
            node
            for selector in TITLE_SELECTORS
            if (node := card.select_one(selector)) is not None
        ),
        None,
    )
    location = _location(card)
    price = _card_price(card)
    specifications = _card_specifications(card)
    area = _parse_area(specifications)
    rooms = _parse_rooms(specifications)
    if link is None or title_node is None or not location:
        return None
    title = normalize_text(title_node.get_text(" ", strip=True))
    if not title or price is None or area is None or rooms is None:
        return None
    city, district = _city_and_district(location)
    if not city:
        return None

    url = _canonical_url(str(link.get("href", "")))
    if not url:
        return None
    canonical_id = _canonical_id(card, link, url)
    fallback_id = build_otodom_fallback_identity(
        resolved_property_type, title, location, area, rooms
    )
    source_listing_id = canonical_id or _canonical_url_identity(url) or fallback_id
    market_type = _market_type_value(card.get("data-market-type"))
    description = ""
    entry = (descriptions or {}).get(url)
    if entry and entry[0] == title:
        description = entry[1]
    # Observed snippets sometimes describe a different apartment area than the
    # visible card (55 versus 63 m2). Do not borrow optional facts from that unit.
    for match in re.finditer(
        r"\b(?:mieszkan\w*|apartament\w*)\s+(?:o\s+)?powierzchni\s+"
        r"(?:użytkowej\s+)?(\d+(?:[.,]\d+)?)\s*m(?:2|²|&sup2;?)", description, re.I,
    ):
        if abs(Decimal(match[1].replace(",", ".")) - area) > Decimal("0.5"):
            description = ""
            break
    facts = normalized_fields(title, description, observed_at.year)
    if descriptions is not None and url in descriptions and entry is None:
        facts = normalized_fields("", "", observed_at.year)
    return PropertyListing.model_validate(
        {
            "source": "otodom",
            "source_listing_id": source_listing_id,
            "url": url,
            "title": title,
            "transaction_type": "sale",
            "property_type": resolved_property_type,
            "market_type": market_type,
            "price_pln": price,
            "area_m2": float(area),
            "rooms": rooms,
            "city": city,
            "district": district,
            "description": f"{location}\n{description}" if description else location,
            **facts,
            "has_garden": None,
            "has_balcony": None,
            "has_terrace": None,
            "fetched_at": observed_at,
        }
    )


def _saved_descriptions(soup: BeautifulSoup) -> dict:
    """Only the observed local searchAds path, bound to visible URL AND title.

    Ignore advertising tags, related ads, agency copy and planned delivery fields.
    Conflicting duplicate snippets cannot supply optional facts.
    """
    node = soup.find("script", id="__NEXT_DATA__", type="application/json")
    if node is None:
        return {}
    try:
        items = json.loads(node.string or "")["props"]["pageProps"]["data"]["searchAds"]["items"]
    except (ValueError, KeyError, TypeError):
        return {}
    if not isinstance(items, list):
        return {}
    result = {}
    for item in items:
        if not isinstance(item, dict) or not all(
            isinstance(item.get(k), str) for k in ("slug", "title", "shortDescription")
        ):
            continue
        slug = item["slug"]
        if not re.fullmatch(r"[\w-]+-ID[A-Za-z0-9]+", slug):
            continue
        url = _canonical_url("/pl/oferta/" + slug)
        # Canonical visible URLs can retain .html; bind both exact route variants.
        value = (normalize_text(item["title"]), item["shortDescription"])
        for key in (url, url + ".html"):
            if key in result and result[key] != value:
                result[key] = None
            else:
                result[key] = value
    return result


def _listing_link(card: Tag) -> Tag | None:
    for selector in (
        'a[data-cy="listing-item-link"][href]',
        'a[data-testid="listing-item-link"][href]',
    ):
        link = card.select_one(selector)
        if isinstance(link, Tag):
            return link
    title_node = next(
        (
            node
            for selector in TITLE_SELECTORS
            if (node := card.select_one(selector)) is not None
        ),
        None,
    )
    node = title_node.parent if title_node is not None else None
    while isinstance(node, Tag) and node is not card:
        if node.name == "a" and node.has_attr("href"):
            return node
        node = node.parent
    return None


def _location(card: Tag) -> str | None:
    for selector in LOCATION_SELECTORS:
        node = card.select_one(selector)
        if node is not None:
            value = normalize_text(node.get_text(" ", strip=True))
            if value:
                return value
    return None


def _parse_price(text: str) -> int | None:
    match = PRICE_PATTERN.fullmatch(normalize_text(text))
    if match is None:
        return None
    digits = re.sub(r"\s", "", match.group(1))
    return int(digits) if digits else None


def _card_price(card: Tag) -> int | None:
    """Read one total price value, never concatenated total and per-square-metre text."""
    container = card.select_one('[data-cy="listing-item-price"]')
    if container is None:
        return None
    for node in container.find_all(["span", "p"], recursive=True):
        if value := _parse_price(node.get_text(" ", strip=True)):
            return value
    return _parse_price(container.get_text(" ", strip=True))


def _card_specifications(card: Tag) -> str:
    specifications = card.find("dl")
    if specifications is None:
        return ""
    return normalize_text(specifications.get_text(" ", strip=True))


def _parse_area(text: str) -> Decimal | None:
    match = AREA_PATTERN.search(text)
    if match is None:
        return None
    normalized = re.sub(r"\s", "", match.group(1)).replace(",", ".")
    try:
        value = Decimal(normalized)
        return value if value > 0 else None
    except InvalidOperation:
        return None


def _parse_rooms(text: str) -> int | None:
    match = ROOMS_PATTERN.search(text)
    return int(match.group(1)) if match is not None else None


def _canonical_url(href: str) -> str:
    if not href.strip():
        return ""
    absolute = urljoin(OTODOM_BASE_URL, href.strip())
    parts = urlsplit(absolute)
    hostname = (parts.hostname or "").casefold()
    if (
        parts.scheme not in {"http", "https"}
        or not parts.netloc
        or not (hostname == "otodom.pl" or hostname.endswith(".otodom.pl"))
    ):
        return ""
    return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))


def _canonical_url_identity(url: str) -> str:
    """Provide a stable same-source identity when Otodom omits its listing ID."""

    if not url:
        return ""
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()
    return f"url-{digest[:24]}"


def _canonical_id(card: Tag, link: Tag, url: str) -> str | None:
    for node in (card, link):
        for attribute in ("data-listing-id", "data-ad-id", "data-id"):
            value = node.get(attribute)
            if isinstance(value, str) and value.strip():
                return value.strip()
    match = URL_ID_PATTERN.search(url)
    return match.group(1) if match is not None else None


def _document_context(soup: BeautifulSoup) -> str:
    values: list[str] = []
    if soup.title:
        values.append(soup.title.get_text(" ", strip=True))
    heading = soup.find("h1")
    if heading:
        values.append(heading.get_text(" ", strip=True))
    for name in ("description", "og:title"):
        meta = soup.find("meta", attrs={"name": name}) or soup.find(
            "meta", attrs={"property": name}
        )
        if isinstance(meta, Tag) and isinstance(meta.get("content"), str):
            values.append(str(meta["content"]))
    return normalize_text(" ".join(values)).casefold()


def _document_property_type(soup: BeautifulSoup) -> PropertyType | None:
    explicit = _property_type_value(
        soup.html.get("data-property-type") if soup.html else None
    )
    if explicit is not None:
        return explicit
    context = _document_context(soup)
    if "mieszkania" in context:
        return PropertyType.APARTMENT
    if "domy" in context:
        return PropertyType.HOUSE
    return None


def _document_transaction_type(soup: BeautifulSoup) -> str | None:
    explicit = _transaction_value(
        soup.html.get("data-transaction-type") if soup.html else None
    )
    if explicit is not None:
        return explicit
    return "sale" if "na sprzedaż" in _document_context(soup) else None


def _property_type_value(value: object) -> PropertyType | None:
    normalized = normalize_text(str(value or "")).casefold()
    if normalized in {"apartment", "mieszkanie", "mieszkania"}:
        return PropertyType.APARTMENT
    if normalized in {"house", "dom", "domy"}:
        return PropertyType.HOUSE
    return None


def _transaction_value(value: object) -> str | None:
    normalized = normalize_text(str(value or "")).casefold()
    return "sale" if normalized in {"sale", "sprzedaż", "na sprzedaż"} else None


def _market_type_value(value: object) -> MarketType:
    normalized = normalize_text(str(value or "")).casefold()
    if normalized in {"primary", "pierwotny", "rynek pierwotny"}:
        return MarketType.PRIMARY
    if normalized in {"secondary", "wtórny", "rynek wtórny"}:
        return MarketType.SECONDARY
    return MarketType.UNKNOWN


def _city_and_district(location: str) -> tuple[str, str | None]:
    components = [canonical_city(normalize_text(part))
                  for part in location.split(",") if part.strip()]
    if not components:
        return "", None
    city_index = next(
        (index for index, value in enumerate(components) if value.casefold() == "kraków"),
        None,
    )
    if city_index is None:
        meaningful = [
            index
            for index, value in enumerate(components)
            if value.casefold() not in REGION_NAMES | COUNTY_NAMES
        ]
        if not meaningful:
            return "", None
        city_index = meaningful[0]
        if len(meaningful) >= 3 or (
            _looks_like_street(components[city_index]) and len(meaningful) > 1
        ):
            city_index = meaningful[1]
    city = components[city_index]
    candidates = [
        value
        for index, value in enumerate(components)
        if index != city_index
        and value.casefold() not in REGION_NAMES | COUNTY_NAMES
        and not _looks_like_street(value)
    ]
    district = candidates[-1] if city.casefold() == "kraków" and candidates else None
    return city, district


def _looks_like_street(value: str) -> bool:
    normalized = value.casefold()
    return any(character.isdigit() for character in value) or normalized.startswith(
        STREET_PREFIXES
    )
