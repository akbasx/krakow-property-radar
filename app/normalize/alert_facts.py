"""Conservative facts explicitly stated in authorized property-alert content."""

import re
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class AlertFacts:
    parking: bool | None
    parking_evidence: str | None
    garden: bool | None
    balcony: bool | None
    terrace: bool | None


_PARKING_NEGATIVE = re.compile(
    r"\b(?:bez|brak)\s+(?:miejsca\s+(?:parkingowego|postojowego)|parkingu|garażu)\b",
    re.IGNORECASE,
)
_PARKING_POSITIVE = re.compile(
    r"\b(?:miejsc(?:e|em)\s+(?:parkingow(?:e|ym)|postojow(?:e|ym))|"
    r"stanowisko\s+postojowe|"
    r"parking\s+w\s+cenie|parking|garaż(?:u|em)?|garaż\s+podziemny)\b",
    re.IGNORECASE,
)


def extract_alert_facts(text: str | None) -> AlertFacts:
    """Extract only explicit, buyer-useful alert facts; leave uncertainty unknown."""

    value = " ".join((text or "").split())
    negative = _PARKING_NEGATIVE.search(value)
    positive = _PARKING_POSITIVE.search(value)
    parking = False if negative else True if positive else None
    evidence = negative.group(0) if negative else positive.group(0) if positive else None
    return AlertFacts(
        parking=parking,
        parking_evidence=evidence,
        garden=_contains(value, r"\b(?:ogród|ogródek|ogrodem|ogródkiem)\b"),
        balcony=_contains(value, r"\b(?:balkon|loggia)\b"),
        terrace=_contains(value, r"\btaras\b"),
    )


def useful_layout_details(text: str | None) -> tuple[str, ...]:
    """Return concise explicit details for presentation, not scoring."""

    value = " ".join((text or "").split())
    checks = (
        (r"\bloggia\b", "Loggia"),
        (r"\bosobna\s+kuchnia\b", "Separate kitchen"),
        (r"\b(?:aneks\s+kuchenny|otwarta\s+kuchnia)\b", "Kitchenette/open kitchen"),
        (r"\b(?:piwnica|piwnicą)\b", "Basement/cellar"),
        (r"\bkomórka\s+lokatorska\b", "Storage room"),
        (r"\b(?:dwupoziomowe|2\s+poziomy)\b", "Duplex/two-level"),
        (r"\bwinda\b", "Elevator"),
    )
    return tuple(label for pattern, label in checks if re.search(pattern, value, re.IGNORECASE))


def _contains(text: str, pattern: str) -> bool | None:
    return True if re.search(pattern, text, re.IGNORECASE) else None
