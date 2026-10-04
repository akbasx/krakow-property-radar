"""Read manually saved apartment/house search cards, with no website access.

Access/compliance: user-supplied local HTML only. No requests, redirects, browser
automation, or decoding of obfuscated archive links. Archived offers are skipped.
"""

import re
from collections import Counter
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path

from bs4 import BeautifulSoup, Tag

from app.gmail.parsers.nieruchomosci_online_urls import (
    canonical_nieruchomosci_url,
    nieruchomosci_identity,
    nieruchomosci_property_type,
)
from app.gmail.parsers.portal_alerts import STREET_PATTERN, parse_area, parse_rooms
from app.inventory.models import InventorySeed
from app.inventory.saved_card_facts import seed_from_saved_card
from app.models.property_listing import PropertyType
from app.normalize import extract_alert_facts

_CARD = ".column-container > div.tile.tile-tile[data-id]"


@dataclass(frozen=True, slots=True)
class NieruchomosciOnlineHtmlParseResult:
    seeds: list[InventorySeed]
    cards_found: int
    duplicates: int
    failures: int
    failure_reasons: dict[str, int]
    failure_contexts: tuple[str, ...]
    encountered_identities: tuple[str, ...]
    promoted_cards: int


class NieruchomosciOnlineHtmlSnapshotParser:
    def parse_file(self, path: str | Path, *, observed_at=None):
        return self.parse_html(Path(path).read_text(encoding="utf-8-sig"),
                               observed_at=observed_at)

    def parse_html(self, html: str, *, observed_at=None):
        soup = BeautifulSoup(html, "html.parser")
        headings = soup.select("#main-sub h1")
        wrappers = soup.select("#main-sub > section.tiles > #tilesWrapper")
        if len(headings) != 1 or len(wrappers) != 1:
            raise ValueError("Unrecognized or ambiguous Nieruchomosci Online results")
        heading = headings[0].get_text(" ", strip=True)
        match = re.match(r"^(Mieszkania|Domy) na sprzedaż\b", heading, re.I)
        if match is None:
            raise ValueError("Not an apartment/house sale search")
        page_type = PropertyType.APARTMENT if match[1].casefold() == "mieszkania" else (
            PropertyType.HOUSE
        )
        cards = [c for c in wrappers[0].select(_CARD)
                 if c.find_parent(["aside", "nav", "footer", "article"]) is None]
        timestamp = observed_at or datetime.now(UTC)
        seeds, contexts, encountered = [], [], []
        seen = {}
        reasons: Counter[str] = Counter()
        duplicates = promoted = failures = 0
        for index, card in enumerate(cards, 1):
            promoted += card.get("data-pie") == "prime"
            link = card.select_one("h2.name > a[href]")
            url = canonical_nieruchomosci_url(str(link["href"])) if link else None
            identity = nieruchomosci_identity(url) if url else None
            if identity:
                encountered.append(identity)
            try:
                seed, errors = _parse_card(card, url, identity, page_type, timestamp)
            except ValueError:
                seed, errors = None, ("invalid_listing_values",)
            if seed is not None and identity in seen:
                if seen[identity] != seed.listing.property_type:
                    seed, errors = None, ("identity_type_conflict",)
                else:
                    duplicates += 1
                    continue
            if seed is None:
                failures += 1
                reasons.update(errors)
                if len(contexts) < 20:
                    contexts.append(f"card {index} ({identity or card.get('data-id')}): "
                                    + ", ".join(errors))
            else:
                seen[identity] = seed.listing.property_type
                seeds.append(seed)
        return NieruchomosciOnlineHtmlParseResult(
            seeds, len(cards), duplicates, failures, dict(reasons), tuple(contexts),
            tuple(encountered), promoted,
        )


def _text(node: Tag | None) -> str:
    return " ".join(node.get_text(" ", strip=True).split()) if node else ""


def _parse_card(card, url, identity, page_type, timestamp):
    if card.get("data-pie") == "archive" or re.search(
        r"\barchiwalne\b", _text(card.select_one(".abap")), re.I,
    ):
        return None, ("archived_listing",)
    if url is None:
        return None, ("missing_canonical_url",)
    property_type = nieruchomosci_property_type(url)
    if property_type != page_type:
        return None, ("property_type_conflict",)
    marker = re.fullmatch(r"(?:a(\d+)|i\d+_(\d+))", str(card.get("data-id", "")))
    if marker is None or (marker[1] or marker[2]) != identity:
        return None, ("ambiguous_identity",)
    title = _text(card.select_one("h2.name > a[href]"))
    description = _text(card.select_one("p.desc"))
    attributes = [_text(n) for n in card.select(".attributes__box--item p")]
    room_values = {parse_rooms(t) for t in attributes if t.startswith("Liczba pokoi:")}
    if len(room_values) > 1:
        return None, ("conflicting_rooms",)
    rooms = next(iter(room_values), None)
    for text in (title, description):
        for m in re.finditer(r"\b(\d+)[ -]+poko(?:jow[ey]|je|i)\b", text, re.I):
            if rooms is not None and int(m[1]) != rooms:
                return None, ("conflicting_rooms",)
    area_text = _text(card.select_one("p.primary-display > span.area"))
    area = parse_area(area_text)
    if property_type is PropertyType.HOUSE and area is not None:
        # Some saved teasers omit the superscript; only an explicit usable-area
        # label can make this a contradiction. Plot area is never used as floor area.
        for m in re.finditer(
            r"\b(?:powierzchni[ae]\s+użytkow[aej]+|użytkow[aej]+)\s*"
            r"(?:domu\s*)?(?:wynosi|:|ok\.|około)?\s*(\d+(?:[.,]\d+)?)\s*"
            r"m(?:2|²)?(?=\s|[.,;)]|$)",
            description, re.I,
        ):
            usable = parse_area(m[1] + " m²")
            if abs(usable - area) > 1:
                return None, ("conflicting_usable_area",)

    # Translate the observed DOM into the existing shared saved-card fields;
    # shared normalization and conservative optional-fact handling stay unchanged.
    normalized = BeautifulSoup("<div></div>", "html.parser")
    fields = {
        "propertyCardTitle": title,
        "propertyCardLocation": _location(card),
        "propertyCardPrice": _text(card.select_one("p.primary-display > span:first-child")),
        "cardPropertyInfoArea": area_text,
        "cardPropertyInfoRooms": f"Liczba pokoi: {rooms}" if rooms else "",
        "cardPropertyInfoFloor": next((t.replace("parter", "0") for t in attributes
                                       if t.startswith("Piętro:")), ""),
    }
    for field, value in fields.items():
        node = normalized.new_tag("span", attrs={"data-cy": field})
        node.string = value
        normalized.div.append(node)
    node = normalized.new_tag("div", attrs={"class": "description__content"})
    optional = [t for t in attributes if t.startswith("Rok budowy:")]
    market = {"primary": "pierwotny", "secondary": "wtórny"}.get(card.get("data-market-type"))
    if market:
        optional.append("Rynek: " + market)
    node.string = "\n".join([description, *optional])
    normalized.div.append(node)
    seed, errors = seed_from_saved_card(
        normalized.div, source="nieruchomosci_online", identity=identity, url=url,
        property_type=property_type.value, timestamp=timestamp,
    )
    if seed is None:
        return seed, errors
    # The shared free-text street regex may consume narrative after an address.
    # This source has a dedicated address-bearing title, so use that evidence only.
    street = STREET_PATTERN.search(title)
    updates = {"street": street.group(0).strip() if street else None}
    # In these titles "Mieszkanie/Dom z ..." is explicit property-specific
    # evidence. Nearby/agency/description parking mentions are not confirmation.
    if re.search(r"\b(?:mieszkanie|apartament|dom)\s+z\s+"
                 r"(?:miejscem (?:parkingowym|postojowym)|garażem)\b", title, re.I):
        facts = extract_alert_facts(title)
        if seed.listing.has_parking is None:
            updates.update(has_parking=facts.parking, parking_description=facts.parking_evidence)
    return replace(seed, listing=seed.listing.model_copy(update=updates)), ()


def _location(card: Tag) -> str:
    node = card.select_one("p.province")
    if node is None:
        return ""
    # Exclude the search radius: "Wieliczka (Kraków + 3 km)" is not Kraków.
    location = " ".join(node.find_all(string=True)).strip()
    location = re.sub(r"\([^)]*\)", "", location)
    location = " ".join(location.split()).strip(" ,")
    # Ordinary cards explicitly separate the city span from a linked district.
    # Put that city first for the shared comma-separated location normalizer.
    city_node = node.select_one(":scope > span.margin-right4")
    city = _text(city_node)
    if city and "," in location and "," not in city:
        parts = [p.strip() for p in location.split(",") if p.strip()]
        if city in parts:
            location = ", ".join([city, *(p for p in parts if p != city)])
    if location.casefold().endswith(" kraków") and "," not in location:
        location = location[:-7].strip() + ", Kraków"
    return location
