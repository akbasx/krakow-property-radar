"""Coarse, project-owned locality bands for the Kraków buyer profile.

These categories describe an approximate search area, not measured distances.
No coordinates or external geocoding are available in the current inventory.
"""

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum


class BuyerLocationClass(StrEnum):
    KRAKOW = "KRAKOW"
    NEAR_KRAKOW = "NEAR_KRAKOW"
    OUTSIDE_TARGET_AREA = "OUTSIDE_TARGET_AREA"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True, slots=True)
class LocationClassification:
    category: BuyerLocationClass
    locality: str
    normalized_locality: str
    evidence: str
    penalty_points: int


# Approximate locality bands are deliberately explicit. They are not used to
# infer kilometre distances, and unlisted localities remain UNKNOWN.
_NEAR_KRAKOW = {
    "rzaska": "Rząska",
    "wieliczka": "Wieliczka",
    "czarnochowice": "Czarnochowice",
    "libertow": "Libertów",
    "skawina": "Skawina",
    "zabierzow": "Zabierzów",
    "zielonki": "Zielonki",
}
_OUTSIDE_TARGET_AREA = {
    "radwanowice": "Radwanowice",
    "gorzkow": "Gorzków",
    "klaj": "Kłaj",
    "myslenice": "Myślenice",
    "mnikow": "Mników",
}

_PENALTIES = {
    BuyerLocationClass.KRAKOW: 0,
    BuyerLocationClass.NEAR_KRAKOW: 0,
    BuyerLocationClass.OUTSIDE_TARGET_AREA: 15,
    BuyerLocationClass.UNKNOWN: 5,
}


def normalize_locality(value: str) -> str:
    folded = unicodedata.normalize("NFKD", value.casefold())
    without_marks = "".join(char for char in folded if not unicodedata.combining(char))
    without_marks = without_marks.replace("ł", "l")
    return re.sub(r"[^a-z0-9]+", " ", without_marks).strip()


def canonical_city(value: str) -> str:
    """Normalize only the known Krakow spelling alias, without guessing locality."""

    if unicodedata.normalize("NFC", value.strip()).casefold() in {"krakow", "kraków"}:
        return "Kraków"
    return value


def preferred_area_bonus(
    values: Iterable[str | None], preferred_areas: Iterable[str], *, krakow: bool
) -> int:
    """Buyer preference only, never a neighborhood quality or distance claim."""
    known = {
        re.sub(r"^dzielnica (?:[ivxlcdm]+|\d+) ", "", normalize_locality(value))
        for value in values if value
    }
    if known & {normalize_locality(area) for area in preferred_areas}:
        return 8
    # Explicit southern/southwestern locality labels; no guessing from street/title.
    southern = {
        "skotniki", "kobierzyn", "sidzina", "kliny", "opatkowice", "swoszowice",
        "lagiewniki", "borek falecki", "lagiewniki borek falecki",
    }
    return 4 if krakow and known & southern else 0


def classify_buyer_location(city: str, preferred_city: str) -> LocationClassification:
    """Classify a city/locality field without inventing exact distances."""

    normalized = normalize_locality(city)
    preferred = normalize_locality(preferred_city)
    if normalized == preferred:
        category = BuyerLocationClass.KRAKOW
        evidence = "city field matches the preferred city"
    elif preferred == "krakow" and normalized in _NEAR_KRAKOW:
        category = BuyerLocationClass.NEAR_KRAKOW
        evidence = "city field matches the project-owned approximate near-Kraków map"
    elif preferred == "krakow" and normalized in _OUTSIDE_TARGET_AREA:
        category = BuyerLocationClass.OUTSIDE_TARGET_AREA
        evidence = "city field matches the project-owned outside-target-area map"
    else:
        category = BuyerLocationClass.UNKNOWN
        evidence = "no coordinates or locality mapping; distance was not inferred"
    return LocationClassification(
        category=category,
        locality=city,
        normalized_locality=normalized,
        evidence=evidence,
        penalty_points=_PENALTIES[category],
    )
