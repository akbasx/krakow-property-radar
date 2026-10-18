"""Conservative, local-file-only extraction for manual enrichment proposals.

Access/compliance: this module accepts caller-supplied local text or HTML only.
It performs no URL access, browser automation, network request, or persistence.
"""

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path

from bs4 import BeautifulSoup

from app.normalize.buyer_criteria import CRITERIA_COLUMNS, extract_buyer_criteria


class Confidence(StrEnum):
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"


@dataclass(frozen=True, slots=True)
class ProposedFact:
    value: object | None
    confidence: Confidence | None = None
    evidence: str | None = None
    reason: str | None = None
    ambiguous: bool = False


@dataclass(frozen=True, slots=True)
class EnrichmentProposal:
    listing_id: int
    source_file: Path
    facts: dict[str, ProposedFact]
    ambiguities: tuple[str, ...] = ()

    def applicable(self, fields: set[str] | None = None) -> dict[str, object]:
        """Return only high-confidence, unambiguous known values."""

        return {
            name: fact.value
            for name, fact in self.facts.items()
            if (fields is None or name in fields)
            and fact.value is not None
            and fact.confidence is Confidence.HIGH
            and not fact.ambiguous
        }


_FIELDS = (
    "parking",
    "year",
    "address",
    "condition",
    "floor",
    "elevator",
    "balcony",
    "terrace",
    "garden",
    "garden_legal_status",
    "notes",
    *(field for field in CRITERIA_COLUMNS if field != "elevator"),
)


def read_local_text(path: Path) -> str:
    """Read a UTF-8 local file and retain only visible text for HTML input."""

    raw = path.read_text(encoding="utf-8")
    if path.suffix.casefold() in {".html", ".htm"}:
        return BeautifulSoup(raw, "html.parser").get_text("\n", strip=True)
    return raw


def propose(listing_id: int, source_file: Path) -> EnrichmentProposal:
    """Create a proposal from one local file, without consulting or changing a DB."""

    text = read_local_text(source_file)
    facts = {name: ProposedFact(None) for name in _FIELDS}
    facts.update(_extract(text))
    ambiguities = _ambiguities(text, facts)
    for name in ambiguities:
        fact = facts[name]
        facts[name] = ProposedFact(
            None,
            fact.confidence,
            fact.evidence,
            "Conflicting structured and descriptive evidence; review required.",
            True,
        )
    return EnrichmentProposal(listing_id, source_file, facts, tuple(sorted(ambiguities)))


def _extract(text: str) -> dict[str, ProposedFact]:
    normalized = _normalize_local_text(text)
    lowered = normalized.casefold()
    facts: dict[str, ProposedFact] = {}
    if match := re.search(r"\brok\s+budowy\s*[:\-]?\s*((?:19|20)\d{2})\b", lowered):
        facts["year"] = _high(
            int(match.group(1)), _excerpt(normalized, match.span()), "Structured year"
        )
    if address := _address(normalized, source_text=text):
        value, span = address
        facts["address"] = _high(value, _excerpt(normalized, span), "Structured address")
    if match := re.search(r"\bparter\b(?:\s*/\s*\d+)?", lowered):
        facts["floor"] = _high(0, _excerpt(normalized, match.span()), "Explicit ground floor")
    elif match := re.search(r"\bpi[e\u0119]tro\s*[:\-]?\s*(-?\d+)\b", lowered):
        facts["floor"] = _high(
            int(match.group(1)), _excerpt(normalized, match.span()), "Structured floor"
        )

    facts.update(_parking(normalized, lowered))
    facts.update(_booleans(normalized, lowered))
    facts.update(_condition(normalized, lowered))
    facts.update(_garden_status(normalized, lowered, facts))
    # Reuse the shared conservative parser, including elevator conflict/future
    # guards. Never let the older boolean helper override those protections.
    facts.pop("elevator", None)
    secondary, _ = extract_buyer_criteria(_repair_mojibake(text))
    facts.update({
        field: _high(value, text, "Explicit secondary listing evidence")
        for field, value in secondary.items() if field in CRITERIA_COLUMNS
    })
    return facts


def _parking(text: str, lowered: str) -> dict[str, ProposedFact]:
    negative = _parking_negative(lowered)
    if negative:
        return {
            "parking": _high(
                "not_available", _excerpt(text, negative.span()), "Explicit absence"
            )
        }
    positive = _parking_positive(lowered)
    if positive:
        return {"parking": _high("confirmed", _excerpt(text, positive.span()), "Explicit parking")}
    return {}


def _parking_negative(text: str):
    return re.search(
        r"\b(?:brak|bez)\s+(?:przynale[\u017cz]nego\s+)?miejsca\s+(?:parkingowego|postojowego)\b",
        text,
    )


def _parking_positive(text: str):
    return re.search(
        r"\b(?:"
        r"miejsce\s+(?:parkingowe|postojowe)\s*:\s*(?:tak|w\s+cenie|included)|"
        r"miejsce\s+(?:parkingowe|postojowe)\s+w\s+gara[\u017cz]u|"
        r"(?:miejsce\s+postojowe\s+przynale[\u017cz]ne|przynale[\u017cz]ne\s+miejsce\s+postojowe)|"
        r"parking\s+(?:included|w\s+cenie)|"
        r"gara[\u017cz]\s+(?:included|w\s+cenie|przynale[\u017cz]ny|w\s+bryle\s+budynku)"
        r")\b",
        text,
    )


def _address(text: str, *, source_text: str) -> tuple[str, tuple[int, int]] | None:
    """Prefer a bounded explicit address section over a title's street mention."""

    structured_match = re.search(
        r"\badres\s*:\s*(.+?)(?=\s+(?:(?:otoczenie|w\s+pobli\u017cu|opis\s+nieruchomo\u015bci)\s*:?)\b|$)",
        text,
        re.IGNORECASE,
    )
    if structured_match:
        value = structured_match.group(1).strip(" ,;.-")
        if value:
            return value, structured_match.span()
    standalone_locations = _main_standalone_locations(source_text)
    if len(standalone_locations) == 1:
        value = standalone_locations[0]
        span = text.find(value)
        return value, (span, span + len(value))
    match = re.search(
        r"\badres\s*:\s*(.+?)(?=\s+(?:w\s+pobli[żz]u|opis\s+nieruchomo[śs]ci)\b|$)",
        text,
        re.IGNORECASE,
    )
    if match:
        value = match.group(1).strip(" ,;.-")
        if value:
            return value, match.span()
    match = re.search(
        r"\bul\.\s*([^\n|]{3,80}?)(?=\s+(?:zobacz|pi[eę]tro)\b|$)",
        text,
        re.IGNORECASE,
    )
    if match:
        value = match.group(1).strip(" ,;.-")
        if value:
            return value, match.span()
    return None


def _booleans(text: str, lowered: str) -> dict[str, ProposedFact]:
    result = {}
    negative = re.search(r"\b(?:brak|bez)\s+windy\b", lowered)
    elevator = negative or re.search(r"\bwinda\b", lowered)
    if elevator:
        result["elevator"] = _high(
            not bool(negative), _excerpt(text, elevator.span()), "Explicit elevator"
        )
    balcony_negative = re.search(r"\b(?:brak|bez)\s+balkon(?:u|ów)?\b", lowered)
    balcony_positive = re.search(r"\b(?:balkon(?:em|u|ami)?|loggia)\b", lowered)
    if balcony_negative or balcony_positive:
        match = balcony_negative or balcony_positive
        assert match is not None
        result["balcony"] = _high(
            not bool(balcony_negative), _excerpt(text, match.span()), "Explicit balcony"
        )
    for field, pattern in {
        "terrace": r"\btaras(?:em|u)?\b",
        "garden": r"\bogr[o\u00f3]d(?:ek|ka|kiem|em|u)?\b",
    }.items():
        if match := re.search(pattern, lowered):
            result[field] = _high(True, _excerpt(text, match.span()), f"Explicit {field}")
    return result


def _condition(text: str, lowered: str) -> dict[str, ProposedFact]:
    from app.enrichment_readiness.rules import normalized_fields

    value = normalized_fields("", text, datetime.now(UTC).year)["condition"]
    return {"condition": _high(value, text, "Explicit condition")} if value else {}


def _garden_status(
    text: str, lowered: str, facts: dict[str, ProposedFact]
) -> dict[str, ProposedFact]:
    if "garden" not in facts:
        return {}
    patterns = (
        (
            "exclusive_use",
            r"\b(?:na\s+wy[\u0142l][\u0105a]czno[\u015b\u0107sc]|wy[\u0142l][\u0105a]czne(?:go)?\s+korzystani[ea])\b",
        ),
        ("shared", r"\b(?:ogr[o\u00f3]d\s+wsp[o\u00f3]lny|wsp[o\u00f3]lne\s+korzystanie)\b"),
        (
            "deeded",
            r"\b(?:ogr[o\u00f3]d\s+przynale[\u017cz]ny|w[\u0142l]asno[\u015b\u0107sc]\s+ogr[o\u00f3]dka)\b",
        ),
    )
    for value, pattern in patterns:
        if match := re.search(pattern, lowered):
            return {
                "garden_legal_status": _high(
                    value, _excerpt(text, match.span()), "Explicit legal/use status"
                )
            }
    return {
        "garden_legal_status": ProposedFact(
            "unknown", Confidence.LOW, None, "Garden presence does not establish legal status."
        )
    }


def _ambiguities(text: str, facts: dict[str, ProposedFact]) -> set[str]:
    """Detect the known structured-balcony versus garden/terrace ambiguity."""

    normalized = _normalize_local_text(text).casefold()
    structured_balcony = re.search(
        r"\bpowierzchnia\s+dodatkowa\s*:\s*balkon\b[^.]{0,80}?\(\s*\d+(?:[,.]\d+)?\s*m(?:²|2)\s*\)",
        normalized,
    )
    ambiguities = set()
    secondary, cautions = extract_buyer_criteria(_repair_mojibake(text))
    ambiguities.update(
        field for field in CRITERIA_COLUMNS
        if any(caution.startswith(f"Conflicting {field} evidence") for caution in cautions)
    )
    if secondary.get("building_condition") == "mixed":
        ambiguities.add("building_condition")
    if len(_main_standalone_locations(text)) > 1:
        ambiguities.add("address")
    balcony_negative = re.search(r"\b(?:brak|bez)\s+balkon(?:u|ów)?\b", normalized)
    balcony_positive = re.search(r"\b(?:balkon(?:em|u|ami)?|loggia)\b", normalized)
    garden_terrace = facts["garden"].value is True and facts["terrace"].value is True
    if _parking_negative(normalized) and _parking_positive(normalized):
        ambiguities.add("parking")
    if structured_balcony:
        if garden_terrace or (balcony_positive and balcony_negative):
            ambiguities.add("balcony")
        return ambiguities
    lowered = " ".join(text.split()).casefold()
    balcony_area = re.search(
        r"\bbalkon\w*\s*(?:o\s+powierzchni)?\s*(\d+(?:[,.]\d+)?)\s*m[²2]",
        lowered,
    )
    if balcony_area and garden_terrace:
        ambiguities.add("balcony")
    if balcony_positive and balcony_negative:
        ambiguities.add("balcony")
    return ambiguities


def _high(value, evidence: str, reason: str) -> ProposedFact:
    return ProposedFact(value, Confidence.HIGH, evidence, reason)


def _excerpt(text: str, span: tuple[int, int], width: int = 90) -> str:
    start = max(0, span[0] - 25)
    end = min(len(text), span[1] + width)
    return text[start:end].strip()


def _normalize_local_text(text: str) -> str:
    """Normalize whitespace and repair a wholly mojibake local snapshot safely."""

    compact = " ".join(_repair_mojibake(text).split())

    return compact


def _repair_mojibake(text: str) -> str:
    """Repair UTF-8 text that was decoded as Latin-1, without changing normal text."""

    try:
        return text.encode("latin-1").decode("utf-8")
    except UnicodeError:
        return text


def _main_standalone_locations(text: str) -> tuple[str, ...]:
    """Return credible standalone locations before the main property-details section."""

    lines = _repair_mojibake(text).splitlines()
    header = []
    for line in lines:
        if line.strip().casefold() in {"mieszkanie na sprzedaż", "property details"}:
            break
        header.append(line.strip())
    voivodeship = r"[a-z\u0105\u0107\u0119\u0142\u0144\u00f3\u015b\u017a\u017c -]+skie"
    location = re.compile(
        rf"^([^,\n]{{2,80}}(?:,\s*[^,\n]{{2,80}}){{2,4}},\s*{voivodeship})$",
        re.IGNORECASE,
    )
    matches = (match.group(1) for line in header if (match := location.match(line)))
    return tuple(dict.fromkeys(matches))
