"""Parse user-saved Domiporta result cards, without website or redirect access.

Access/compliance: local user-authorized HTML only; see docs/domiporta-local-html.md.
No requests, remote assets, tracking decoding, or website automation are used.
"""

import re
from collections import Counter
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

from bs4 import BeautifulSoup, Tag

from app.gmail.parsers.portal_alerts import AREA_PATTERN, PRICE_PATTERN, parse_area, parse_price
from app.inventory.models import InventorySeed
from app.inventory.saved_card_facts import _parking, seed_from_saved_card
from app.location_classification import canonical_city
from app.models.property_listing import PropertyType
from app.normalize import extract_alert_facts
from app.normalize.location import corroborated_street

_OFFER = re.compile(
    r"/nieruchomosci/sprzedam-(mieszkanie|kawalerke|dom)-"
    r"[a-z0-9]+(?:-[a-z0-9]+)*/([1-9][0-9]{0,11})"
)
_UNIT = re.compile(r"/nowe/ogloszenie/[a-z0-9]+(?:[-_][a-z0-9]+)*_([1-9][0-9]{0,11})")
_HOSTS = {"domiporta.pl", "www.domiporta.pl"}
_FORBIDDEN = ["nav", "footer", "aside", "header", "script", "style", "form", "template"]
_PARKING_CONTEXT = re.compile(
    r"\b(?:w pobliżu|w okolicy|obok|nieopodal|sąsiedztw\w*|ogólnodostępn\w*|"
    r"publiczn\w*|agencj\w*|biur[ao]|dla klientów)\b", re.I,
)


def canonical_domiporta_url(raw: str) -> str | None:
    """Validate an observed individual-offer route before dropping tracking data."""

    if not raw or len(raw) > 4096 or re.search(r"[\s\\\x00-\x1f\x7f]", raw):
        return None
    try:
        parsed = urlsplit(raw)
        if raw.startswith("/") and not raw.startswith("//"):
            if parsed.scheme or parsed.netloc:
                return None
        elif (
            parsed.scheme != "https" or parsed.hostname not in _HOSTS
            or parsed.username is not None or parsed.password is not None
            or parsed.port not in (None, 443)
            or parsed.netloc.casefold() not in _HOSTS | {h + ":443" for h in _HOSTS}
        ):
            return None
    except ValueError:
        return None
    if not (_OFFER.fullmatch(parsed.path) or _UNIT.fullmatch(parsed.path)):
        return None
    return "https://www.domiporta.pl" + parsed.path


def domiporta_identity(url: str) -> str | None:
    canonical = canonical_domiporta_url(url)
    if canonical is None:
        return None
    path = urlsplit(canonical).path
    if match := _OFFER.fullmatch(path):
        return match[2]
    match = _UNIT.fullmatch(path)
    return "dprp-" + match[1] if match else None


def domiporta_property_type(url: str) -> PropertyType | None:
    canonical = canonical_domiporta_url(url)
    match = _OFFER.fullmatch(urlsplit(canonical).path) if canonical else None
    if match:
        return PropertyType.HOUSE if match[1] == "dom" else PropertyType.APARTMENT
    # New-development unit URLs encode neither type nor transaction; the parser
    # requires agreeing sale-page context and listing-local visible type instead.
    return None


@dataclass(frozen=True, slots=True)
class DomiportaHtmlParseResult:
    seeds: list[InventorySeed]
    cards_found: int
    duplicates: int
    failures: int
    failure_reasons: dict[str, int]
    failure_contexts: tuple[str, ...]
    encountered_identities: tuple[str, ...]
    promoted_cards: int


class DomiportaHtmlSnapshotParser:
    def parse_file(self, path: str | Path, *, observed_at=None):
        return self.parse_html(Path(path).read_text(encoding="utf-8-sig"),
                               observed_at=observed_at)

    def parse_html(self, html: str, *, observed_at=None):
        soup = BeautifulSoup(html, "html.parser")
        headings = soup.select("h1.summary__title")
        wrappers = soup.select(".listing__container > .js-listing.ext-list")
        if len(headings) != 1 or len(wrappers) != 1:
            raise ValueError("Unrecognized or ambiguous Domiporta results")
        heading = _text(headings[0])
        title = _text(soup.title)
        apartment = heading.startswith("Mieszkania:") and title.startswith("Mieszkania na sprzedaż")
        house = heading.startswith("Domy na sprzedaż:") and title.startswith("Domy na sprzedaż")
        if not (apartment or house):
            raise ValueError("Not an apartment/house sale search")
        page_type = PropertyType.APARTMENT if apartment else PropertyType.HOUSE
        cards = [c for c in wrappers[0].select(
            ":scope > ul.grid > li.grid-item > article.sneakpeak"
        ) if c.find_parent(_FORBIDDEN) is None]
        timestamp = observed_at or datetime.now(UTC)
        seeds, contexts, encountered = [], [], []
        seen = {}
        reasons: Counter[str] = Counter()
        duplicates = promoted = failures = 0
        for index, card in enumerate(cards, 1):
            promoted += bool(card.select_one(".sneakpeak__picture > .sneakpeak__type--blue"))
            for excluded in card.find_all(_FORBIDDEN):
                excluded.decompose()
            try:
                seed, errors, identity = _parse_card(card, page_type, timestamp)
            except ValueError:
                seed, errors, identity = None, ("invalid_listing_values",), None
            if identity:
                encountered.append(identity)
            if seed is not None and identity in seen:
                if seen[identity] != seed.listing.property_type:
                    seed, errors = None, ("identity_type_conflict",)
                else:
                    duplicates += 1
                    continue
            if seed is None:
                failures += 1
                reasons.update(errors)
                contexts.append(f"card {index} ({identity or card.get('data-detail-id')}): "
                                + ", ".join(errors))
            else:
                seen[identity] = seed.listing.property_type
                seeds.append(seed)
        return DomiportaHtmlParseResult(
            seeds, len(cards), duplicates, failures, dict(reasons), tuple(contexts),
            tuple(encountered), promoted,
        )


def _text(node: Tag | None) -> str:
    # No separator between m and <sup>2</sup>: the shared area parser expects m2.
    return " ".join(node.get_text("", strip=False).split()) if node else ""


def _values(card, selector, parse):
    texts = [_text(n) for n in card.select(selector)]
    values = [parse(t) for t in texts]
    return texts, values


def _parse_card(card, page_type, timestamp):
    links = card.select(".sneakpeak__picture > a[href], .sneakpeak__data a.sneakpeak__title[href], "
                        ".sneakpeak__buttons > a.sneakpeak__button--more[href]")
    urls = {canonical_domiporta_url(str(a["href"])) for a in links}
    if None in urls or not urls:
        return None, ("missing_canonical_url",), None
    identities = {domiporta_identity(u) for u in urls}
    if len(identities) != 1 or len(urls) != 1:
        return None, ("ambiguous_identity",), None
    identity = next(iter(identities))
    url = next(iter(urls))
    marker = str(card.get("data-detail-id", ""))
    expected = "/DPRP/" + identity[5:] if identity.startswith("dprp-") else identity
    if marker != expected:
        return None, ("ambiguous_identity",), identity
    location_text = _text(card.select_one(".sneakpeak__title--inblock"))
    location_match = re.fullmatch(r"(mieszkanie|dom)\s+(.+)", location_text)
    if not location_match:
        return None, ("missing_location",), identity
    visible_type = PropertyType.HOUSE if location_match[1] == "dom" else PropertyType.APARTMENT
    url_type = domiporta_property_type(url)
    if visible_type != page_type or (url_type is not None and url_type != page_type):
        return None, ("property_type_conflict",), identity
    title = _text(card.select_one("h2.sneakpeak__title--bold"))
    description = _text(card.select_one("p.sneakpeak__description"))
    fields = {}
    checks = (
        ("price", ".sneakpeak__price_value", PRICE_PATTERN, parse_price),
        ("area", ".sneakpeak__details_item--area", AREA_PATTERN, parse_area),
        ("rooms", ".sneakpeak__details_item--room", re.compile(r"[1-9][0-9]?"), int),
    )
    for name, selector, pattern, parse in checks:
        texts, values = _values(
            card, selector, lambda t, p=parse, r=pattern: p(t) if r.fullmatch(t) else None,
        )
        if not values or None in values:
            return None, ("missing_" + name,), identity
        if len(set(values)) != 1:
            return None, ("conflicting_" + name,), identity
        fields[name] = (texts[0], values[0])
    area, rooms, price = fields["area"][1], fields["rooms"][1], fields["price"][1]
    for m in re.finditer(
        r"\bcena(?:\s+(?:całkowita|mieszkania|domu))?\s*:\s*([\d\s]+zł)\b",
        description, re.I,
    ):
        if parse_price(m[1]) != price:
            return None, ("conflicting_price",), identity
    for text in (title, description):
        for m in re.finditer(r"\b(\d+)[ -]+poko(?:jow[ey]|je|i)\b", text, re.I):
            if int(m[1]) != rooms:
                return None, ("conflicting_rooms",), identity
    for m in AREA_PATTERN.finditer(title):
        # Titles also describe balconies, gardens and plots. Compare an area
        # only when the preceding clause does not label one of those objects.
        prefix = title[:m.start()].split(",")[-1].split("(")[-1]
        if re.search(r"\b(?:ogr\w*|dział\w*|balkon\w*|taras\w*|garaż\w*)\b", prefix, re.I):
            continue
        token = m[1]
        tolerance = 0.5 if token.isdigit() else 0.01
        if abs(parse_area(m[0]) - area) > tolerance:
            return None, ("conflicting_usable_area",), identity
    # Generic area references in house snippets may mean plot/total/garden area.
    # Compare only explicit usable-area evidence; shared normalization checks it.
    if page_type is PropertyType.APARTMENT:
        for text in (title, description):
            for m in re.finditer(
                r"(?:mieszkanie|apartament)\s+(\d+(?:[.,]\d+)?)\s*m(?:2|²)|"
                r"(?:o\s+)?(?:pow\.|powierzchni)\s*(\d+(?:[.,]\d+)?)\s*m(?:2|²)",
                text, re.I,
            ):
                token = m[1] or m[2]
                other = parse_area(token + " m2")
                tolerance = 0.5 if token.isdigit() else 0.01
                if abs(other - area) > tolerance:
                    return None, ("conflicting_usable_area",), identity
    psm_texts, psm_values = _values(
        card, ".sneakpeak__details_item--price",
        lambda t: parse_price(t) if re.fullmatch(r"[\d\s]+ zł/m2", t) else None,
    )
    if psm_texts and (None in psm_values or len(set(psm_values)) != 1
                      or abs(psm_values[0] - price / area) > 1):
        return None, ("conflicting_price_per_m2",), identity

    normalized = BeautifulSoup("<div></div>", "html.parser")
    location = location_match[2]
    components = [part.strip() for part in location.split(",") if part.strip()]
    components = [canonical_city(part) for part in components]
    if not components:
        return None, ("missing_location",), identity
    # Observed location ordering is city, district, neighbourhood, street. A
    # second component alone may be a street, so do not invent a district there.
    normalized_location = components[0]
    if components[0].casefold() == "kraków" and len(components) >= 3:
        normalized_location = ", ".join(components[:2])
    for field, value in {
        "propertyCardTitle": title, "propertyCardLocation": normalized_location,
        "propertyCardPrice": fields["price"][0], "cardPropertyInfoArea": fields["area"][0],
        "cardPropertyInfoRooms": f"Liczba pokoi: {rooms}",
    }.items():
        node = normalized.new_tag("span", attrs={"data-cy": field})
        node.string = value
        normalized.div.append(node)
    node = normalized.new_tag("div", attrs={"class": "description__content"})
    node.string = description
    normalized.div.append(node)
    seed, errors = seed_from_saved_card(
        normalized.div, source="domiporta", identity=identity, url=url,
        property_type=page_type.value, timestamp=timestamp,
    )
    if seed is None:
        return None, errors, identity
    # Shared parking patterns are deliberately narrower than generic mentions.
    # A title clause 'z ... garażem/miejscem parkingowym' describes this offer;
    # nearby amenities, public parking and agency copy are never affirmative.
    affirmative = re.search(
        r"\bz\s+(?:(?:dużym|własnym|prywatnym)\s+)?"
        r"(?:garażem|miejscem (?:parkingowym|postojowym))\b", title, re.I,
    )
    if _PARKING_CONTEXT.search(title):
        affirmative = None
    evidence = [part for part in re.split(r"(?<=[.!?;])\s+|\n", description)
                if not _PARKING_CONTEXT.search(part)]
    parking_values = {_parking(part) for part in evidence} - {None}
    parking = next(iter(parking_values)) if len(parking_values) == 1 else None
    facts = extract_alert_facts(affirmative[0]) if affirmative else None
    if not parking_values and facts:
        parking = facts.parking
    street = corroborated_street(description, location) or seed.listing.street
    if street:
        # Saved snippets can end midway through an address or concatenate the
        # next sentence. Do not persist truncated addresses or narrative as a street.
        street = re.split(r"\s+[-–—]\s+|[|:]", street, maxsplit=1)[0].strip()
        if "..." in street or "…" in street or re.search(
            r"\b(?:mieszkanie|dom|sprzedaż|położon\w*|zlokalizowan\w*)\b", street, re.I,
        ):
            street = None
    updates = {"has_parking": parking,
               "parking_description": facts.parking_evidence if facts and parking else None,
               "description": f"{location}\n{description}", "street": street}
    return replace(seed, listing=seed.listing.model_copy(update=updates)), (), identity
