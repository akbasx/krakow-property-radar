"""Normalize isolated saved result cards with the observed shared field selectors."""

import re
from datetime import datetime

from bs4 import Tag

from app.gmail.parsers.portal_alerts import (
    AREA_PATTERN,
    PRICE_PATTERN,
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
from app.normalize.location import corroborated_street, street_from_field


def card_text(card: Tag, field: str) -> str:
    node = card.select_one(f'[data-cy="{field}"]')
    return " ".join(node.get_text(" ", strip=True).split()) if node else ""


def seed_from_saved_card(
    card: Tag, *, source: str, identity: str | None, url: str | None,
    property_type: str | None, timestamp: datetime, check_title_rooms: bool = False,
) -> tuple[InventorySeed | None, tuple[str, ...]]:
    """Keep money/area parsing and optional evidence confined to one property card."""

    title = card_text(card, "propertyCardTitle")
    location = card_text(card, "propertyCardLocation")
    price_text = card_text(card, "propertyCardPrice")
    area_text = card_text(card, "cardPropertyInfoArea")
    price = parse_price(price_text) if PRICE_PATTERN.fullmatch(price_text) else None
    area = parse_area(area_text) if AREA_PATTERN.fullmatch(area_text) else None
    rooms = parse_rooms(card_text(card, "cardPropertyInfoRooms").replace("pokój", "pokoje"))
    city, district = _city_and_district(location)
    errors = tuple(name for name, value in (
        ("missing_canonical_url", url), ("missing_title", title), ("missing_price", price),
        ("missing_area", area), ("missing_rooms", rooms), ("missing_location", city),
    ) if not value)
    if errors:
        return None, errors
    description_node = card.select_one(".description__content")
    description = description_node.get_text(" ", strip=True) if description_node else ""
    if property_type == "house":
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
    if match := re.search(r"liczba\s+pokoi\s*:\s*(\d+)", description, re.I):
        if int(match.group(1)) != rooms:
            return None, ("conflicting_rooms",)
    if check_title_rooms:
        for match in re.finditer(r"(?<![\d–-])\b(\d+)\s+poko(?:i|je)\b", title, re.I):
            if int(match.group(1)) != rooms:
                return None, ("conflicting_rooms",)
    condition = classify_property_condition(f"{title}\n{description}")
    floor_text = card_text(card, "cardPropertyInfoFloor")
    floor = total_floors = None
    if floor_text:
        normalized = floor_text.replace("parter", "piętro 0").replace("piętro ", "Piętro: ")
        floor, total_floors = parse_floor(normalized)
        if floor is None and (match := re.fullmatch(r"Piętro: (\d+)", normalized)):
            floor, total_floors = parse_floor(f"{match.group(1)} piętro")
    parking = _parking(description)
    if property_type == "house" and parking is None:
        if re.search(r"\b(?:bez|brak) garażu\b", title, re.I):
            parking = False
        elif re.search(r"\bgaraż w cenie\b|\bdom z garażem\b", title, re.I):
            parking = True
    outdoors = extract_alert_facts(title)
    # The shared DOM nests a separate advertisement/title span, prose and footer.
    # Read each separately for streets; flattening them consumed the next field.
    street_fields = [node.get_text(" ", strip=True)
                     for node in description_node.find_all(["div", "span"], recursive=False)
                     if "description__footer" not in node.get("class", [])
                     ] if description_node else []
    street = corroborated_street(description, location) or next(
        (value for field in street_fields or [description]
         if (value := street_from_field(field))), None,
    )
    market_match = re.search(r"\brynek\s*:\s*(pierwotny|wtórny)\b", description, re.I)
    listing = PropertyListing.model_validate({
        "source": source, "source_listing_id": identity, "url": url,
        "title": title, "transaction_type": "sale", "property_type": property_type,
        "market_type": (MarketType.PRIMARY if market_match.group(1).casefold() == "pierwotny"
                        else MarketType.SECONDARY) if market_match else MarketType.UNKNOWN,
        "price_pln": price, "area_m2": area, "rooms": rooms, "city": city,
        "district": district, "description": f"{location}\n{description}",
        "floor": floor, "total_floors": total_floors, "construction_year": parse_year(description),
        "has_parking": parking, "has_garden": outdoors.garden,
        "has_balcony": outdoors.balcony, "has_terrace": outdoors.terrace,
        "condition": None if condition is PropertyCondition.UNKNOWN else condition,
        "street": street, "fetched_at": timestamp,
    })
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
