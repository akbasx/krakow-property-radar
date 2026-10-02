"""Parse manually saved Morizon apartment/house results, never request a website.

Access/compliance: caller-provided browser snapshots only; no downloads, redirects,
browser automation, or bypass of access restrictions. DOM verified on local snapshots.
"""

import hashlib
import re
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup, Tag

from app.gmail.parsers.portal_alerts import (
    AREA_PATTERN,
    PRICE_PATTERN,
    STREET_PATTERN,
    parse_area,
    parse_floor,
    parse_price,
    parse_rooms,
    parse_year,
)
from app.inventory.models import InventorySeed
from app.inventory.otodom_html import _city_and_district
from app.models.property_listing import MarketType, PropertyCondition, PropertyListing
from app.normalize import classify_property_condition, extract_alert_facts

_HOSTS = {"morizon.pl", "www.morizon.pl"}
_PATH = re.compile(r"/oferta/sprzedaz-(?P<kind>mieszkanie|dom)-[a-z0-9-]+(?:\.html)?\Z", re.I)
_ID = re.compile(r"-mzn(\d+)(?:\.html)?\Z", re.I)
_RESULT_SECTION = "#pageListingProperty main .container-with-sidebar > section"
_CARD = 'a.property-card[data-cy="propertyUrl"]'


def canonical_morizon_url(href: str) -> str | None:
    """Validate a locally evidenced apartment/house offer; never resolve a redirect."""

    if not href or re.search(r"[\x00-\x20\\]", href):
        return None
    try:
        parsed = urlsplit(urljoin("https://www.morizon.pl", href))
        if (parsed.scheme not in {"http", "https"} or parsed.hostname not in _HOSTS
                or parsed.username is not None or parsed.password is not None
                or parsed.port is not None or not _PATH.fullmatch(parsed.path)):
            return None
    except ValueError:
        return None
    return urlunsplit((parsed.scheme, parsed.hostname, parsed.path, "", ""))


def morizon_identity(url: str) -> str:
    """Match Gmail's mzn identity; only a validated offer URL may supply fallback."""

    match = _ID.search(urlsplit(url).path)
    return f"mzn{match.group(1)}" if match else (
        "url-" + hashlib.sha256(url.encode("utf-8")).hexdigest()[:24]
    )


@dataclass(frozen=True, slots=True)
class MorizonHtmlParseResult:
    seeds: list[InventorySeed]
    cards_found: int
    duplicates: int
    failures: int
    failure_reasons: dict[str, int]
    failure_contexts: tuple[str, ...] = ()
    encountered_identities: tuple[str, ...] = ()


class MorizonHtmlSnapshotParser:
    """Use the real result-section/card markers, for normal and promoted cards."""

    def parse_file(self, path: str | Path, *, observed_at=None) -> MorizonHtmlParseResult:
        return self.parse_html(Path(path).read_text(encoding="utf-8-sig"),
                               observed_at=observed_at)

    def parse_html(self, html: str, *, observed_at=None) -> MorizonHtmlParseResult:
        soup = BeautifulSoup(html, "html.parser")
        sections = [s for s in soup.select(_RESULT_SECTION)
                    if s.select_one(".listing__pagination") is not None
                    or _single_page_house_search(s)]
        # Multiple result regions are not safely attributable to the main search.
        if len(sections) != 1:
            raise ValueError("Unrecognized or ambiguous Morizon result section")
        cards = [c for c in sections[0].select(_CARD)
                 if c.find_parent(attrs={"data-property-id": True}) is not None
                 and c.find_parent(["aside", "nav", "footer"]) is None]
        timestamp = observed_at or datetime.now(UTC)
        seeds = []
        seen = {}
        failures = duplicates = 0
        reasons: Counter[str] = Counter()
        contexts = []
        encountered = []
        for index, card in enumerate(cards, 1):
            if raw_url := canonical_morizon_url(str(card.get("href", ""))):
                encountered.append(morizon_identity(raw_url))
            try:
                seed, errors = _parse_card(card, timestamp)
            except ValueError:
                seed, errors = None, ("invalid_listing_values",)
            if seed is None:
                failures += 1
                reasons.update(errors)
                if len(contexts) < 20:
                    contexts.append(f"card {index}: {', '.join(errors)}")
            elif seed.listing.source_listing_id in seen:
                if seen[seed.listing.source_listing_id] != seed.listing.property_type:
                    failures += 1
                    reasons["identity_type_conflict"] += 1
                    contexts.append(f"card {index}: identity_type_conflict")
                else:
                    duplicates += 1
            else:
                seen[seed.listing.source_listing_id] = seed.listing.property_type
                seeds.append(seed)
        return MorizonHtmlParseResult(seeds, len(cards), duplicates, failures,
                                      dict(reasons), tuple(contexts), tuple(encountered))


def _text(card: Tag, field: str) -> str:
    node = card.select_one(f'[data-cy="{field}"]')
    return " ".join(node.get_text(" ", strip=True).split()) if node else ""


def _single_page_house_search(section: Tag) -> bool:
    """The observed one-page house search has no pagination; require both markers."""

    heading = section.select_one("h1")
    return bool(heading and re.search(r"\bdomy na sprzedaż\b", heading.get_text(), re.I)
                and section.select_one('.breadcrumb-wrapper a[href="/domy/"]'))


def _parse_card(card: Tag, timestamp: datetime) -> tuple[InventorySeed | None, tuple[str, ...]]:
    url = canonical_morizon_url(str(card.get("href", "")))
    title = _text(card, "propertyCardTitle")
    location = _text(card, "propertyCardLocation")
    price_text = _text(card, "propertyCardPrice")
    area_text = _text(card, "cardPropertyInfoArea")
    price = parse_price(price_text) if PRICE_PATTERN.fullmatch(price_text) else None
    area = parse_area(area_text) if AREA_PATTERN.fullmatch(area_text) else None
    rooms = parse_rooms(_text(card, "cardPropertyInfoRooms").replace("pokój", "pokoje"))
    city, district = _city_and_district(location)
    errors = tuple(name for name, value in (
        ("missing_canonical_url", url), ("missing_title", title), ("missing_price", price),
        ("missing_area", area), ("missing_rooms", rooms), ("missing_location", city),
    ) if not value)
    if errors:
        return None, errors
    kind = _PATH.fullmatch(urlsplit(url).path).group("kind").casefold()
    property_type = "house" if kind == "dom" else "apartment"
    description_node = card.select_one(".description__content")
    description = description_node.get_text(" ", strip=True) if description_node else ""
    if property_type == "house":
        # Two observed cards advertise total area but explicitly give smaller usable area.
        # Do not silently choose a competing measurement for the buyer's area field.
        area_value = r"\d+(?:[.,]\d+)?\s*m(?:2|²)"
        usable_patterns = (
            rf"({area_value})\s*powierzchni użytkowej",
            rf"(?:powierzchnia|pow\.)\s*użytkowa(?:\s+domu)?\s*"
            rf"(?:wynosi|:|ok\.|około)?\s*({area_value})",
        )
        for pattern in usable_patterns:
            for match in re.finditer(pattern, description, re.I):
                usable_area = parse_area(match.group(1))
                if usable_area is not None and abs(usable_area - area) > 1:
                    return None, ("conflicting_usable_area",)
    # Do not hide explicit contradictory room counts behind a card's headline facts.
    if match := re.search(r"liczba\s+pokoi\s*:\s*(\d+)", description, re.I):
        if int(match.group(1)) != rooms:
            return None, ("conflicting_rooms",)
    evidence = f"{title}\n{description}"
    condition = classify_property_condition(evidence)
    floor_text = _text(card, "cardPropertyInfoFloor")
    floor = total_floors = None
    if floor_text:
        normalized = floor_text.replace("parter", "piętro 0").replace("piętro ", "Piętro: ")
        floor, total_floors = parse_floor(normalized)
        if floor is None and (match := re.fullmatch(r"Piętro: (\d+)", normalized)):
            floor, total_floors = parse_floor(f"{match.group(1)} piętro")
    parking = _parking(description)
    if property_type == "house" and parking is None:
        # An explicit inclusion claim, not the bare word garage or nearby parking.
        if re.search(r"\b(?:bez|brak) garażu\b", title, re.I):
            parking = False
        elif re.search(r"\bgaraż w cenie\b|\bdom z garażem\b", title, re.I):
            parking = True
    outdoors = extract_alert_facts(title)  # Listing title, not nearby amenities in description.
    street_match = STREET_PATTERN.search(description)
    market_match = re.search(r"\brynek\s*:\s*(pierwotny|wtórny)\b", description, re.I)
    listing = PropertyListing.model_validate({
        "source": "morizon", "source_listing_id": morizon_identity(url), "url": url,
        "title": title, "transaction_type": "sale", "property_type": property_type,
        "market_type": (MarketType.PRIMARY if market_match.group(1).casefold() == "pierwotny"
                        else MarketType.SECONDARY) if market_match else MarketType.UNKNOWN,
        "price_pln": price, "area_m2": area, "rooms": rooms, "city": city,
        "district": district, "description": f"{location}\n{description}",
        "floor": floor, "total_floors": total_floors, "construction_year": parse_year(description),
        "has_parking": parking, "has_garden": outdoors.garden,
        "has_balcony": outdoors.balcony, "has_terrace": outdoors.terrace,
        "condition": None if condition is PropertyCondition.UNKNOWN else condition,
        "street": street_match.group(0).strip() if street_match else None, "fetched_at": timestamp,
    })
    # Existing richer monitored/seeded records retain their facts and price.
    return InventorySeed(listing, timestamp, preserve_existing=True), ()


def _parking(text: str) -> bool | None:
    negative = re.search(
        r"\b(?:brak|bez)\s+(?:przynależnego\s+)?miejsca\s+(?:parkingowego|postojowego)\b",
        text, re.I,
    )
    structured = re.search(r"\b(?:miejsce parkingowe|parking|garaż)\s*:\s*(tak|nie|brak)\b",
                           text, re.I)
    positive = re.search(
        r"\b(?:do mieszkania przynależy miejsce (?:parkingowe|postojowe)|"
        r"miejsce (?:parkingowe|postojowe) (?:w cenie|przynależne)|"
        r"przynależne miejsce (?:parkingowe|postojowe))\b", text, re.I,
    )
    if negative or (structured and structured.group(1).casefold() in {"nie", "brak"}):
        return False
    return True if positive or structured else None
