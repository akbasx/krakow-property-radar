"""Conservative rules for explicit local facts, independent of buyer scoring.

Access/compliance: caller-provided text only; no marketplace or network access.
Weak, negated, hypothetical and partial-property statements stay review evidence.
"""

import re
from dataclasses import asdict, dataclass, field

from app.normalize.condition import classify_property_condition, developer_standard_match


@dataclass(frozen=True)
class Evidence:
    value: object
    evidence_type: str
    excerpt: str
    extraction_rule: str
    confidence: str = "HIGH"
    details: dict = field(default_factory=dict)

    def to_dict(self):
        return asdict(self)


def _match(pattern, text):
    return re.search(pattern, text, re.I)


def _evidence(value, kind, text, rule, *, weak=False, **details):
    return Evidence(value, kind, text, rule, "LOW" if weak else "HIGH", details)


_PARKING = (
    r"(?:parking(?:u|iem|i|[oó]w|om|ach)?|gara[zż](?:u|em|e|y|ami|ach|om)?|"
    r"miejsc(?:e|a|em|u|ami)?\s+(?:parkingow|postojow)(?:e|ego|ym|ych|ymi))"
)
_PUBLIC = (
    r"\b(?:publiczn\w*|og[oó]lnodost[eę]pn\w*|uliczn\w*|street|public|nearby|"
    r"w\s+pobli[zż]u|w\s+okolicy|w\s+s[aą]siedztwie|przy\s+ulicy|"
    r"na\s+ulicy|nieopodal|infrastrukt\w*)\b"
)
_UNCERTAIN = (
    r"\?|\b(?:czy|if|whether|possible|mo[zż]e|ewentual\w*|prawdopodob\w*|by[cć]\s+mo[zż]e|"
    r"je[sś]li|gdyby|po\s+wyko[nń]czeniu|po\s+remoncie\s+b[eę]dzie|"
    r"b[eę]dzie|planowan\w*|could|would|planned|will|after\s+renovation)\b"
)
_PARTIAL = (
    r"\b(?:[łl]azienk\w*|kuchni\w*|sypialni\w*|pok[oó]j|dach\w*|elewacj\w*|"
    r"klatk\w*|budyn\w*|blok\w*|poddasz\w*|strych\w*|balkon\w*|"
    r"building|roof|bathroom|kitchen|attic|balcony)\b"
)


def parking_evidence(text, kind):
    """Parking must be attached to the offer, never merely surrounding amenities."""
    if not _match(_PARKING + r"|\b(?:parking|gara[zż]\w*)\b", text):
        return []
    if _match(_PUBLIC, text) or _match(
        r"\b(?:mo[zż]liwo[sś][cć]\s+wynaj|"
        r"mo[zż]na\s+parkowa[cć]|perhaps|could)\b",
        text,
    ):
        return [_evidence(None, kind, text, "parking.context_only", weak=True)]
    negative = _match(
        r"\b(?:brak|bez)\s+(?:przynale[zż]nego\s+)?"
        r"(?:parkingu|miejsca\s+(?:parkingowego|postojowego))\b|"
        r"\b(?:parking|miejsce\s+(?:parkingowe|postojowe))\s*:\s*(?:nie|brak)\b|"
        r"\bno\s+(?:private\s+)?parking\b",
        text,
    )
    positive = _match(
        r"\b(?:parking|miejsce\s+(?:parkingowe|postojowe))\s*:\s*(?:tak|yes)\b|"
        rf"\b{_PARKING}\s+(?:w\s+cenie|przynale[zż]n\w*|included|"
        r"dost[eę]pn\w*\s+do\s+(?:zakupu|dokupienia)|do\s+dokupienia)\b|"
        rf"\b(?:przynale[zż]n\w*|w[łl]asn\w*|prywatn\w*)\s+{_PARKING}\b|"
        r"\b(?:do\s+(?:mieszkania|lokalu|domu)\s+przynale[zż]y)\s+"
        rf"(?:\w+\s+)?{_PARKING}\b|"
        r"\b(?:mieszkanie|apartament|dom|lokal)\s+z\s+"
        r"(?:(?:w[łl]asnym|prywatnym|du[zż]ym)\s+)?"
        r"(?:gara[zż]em|miejscem\s+(?:parkingowym|postojowym))\b|"
        rf"\b{_PARKING}\s+(?:obowi[aą]zkow\w*\s+)?dodatkowo\s+p[łl]atn\w*\b|"
        rf"\b(?:obowi[aą]zkowy|mandatory)\s+zakup\s+{_PARKING}\b|"
        r"\bparking\s+(?:included|available\s+for\s+purchase)\b",
        text,
    )
    details = {"parking_type": "unspecified", "payment": "unspecified"}
    if _match(r"\b(?:podziemn\w*|underground)\b", text):
        details["parking_type"] = "underground"
    elif _match(r"\bgara[zż]\w*\b", text):
        details["parking_type"] = "garage"
    elif _match(r"\b(?:naziemn\w*|zewn[eę]trzn\w*|outdoor)\b", text):
        details["parking_type"] = "outdoor"
    if _match(r"\b(?:obowi[aą]zkow\w*|mandatory)\b", text):
        details["payment"] = "mandatory_extra_purchase"
    elif _match(r"\b(?:dokupienia|dodatkowo\s+p[łl]atn\w*|for\s+purchase)\b", text):
        details["payment"] = "extra_paid"
    elif _match(r"\b(?:w\s+cenie|included)\b", text):
        details["payment"] = "included"
    if _match(r"\bw\s+cenie\s+\d", text):
        details["payment"] = "quoted_price"
    result = []
    if negative:
        result.append(
            _evidence(
                False, kind, text, "parking.explicit_absence", weak=bool(_match(_UNCERTAIN, text))
            )
        )
    if positive:
        for match in positive.re.finditer(text):
            # 'Bez przynależnego miejsca' contains an affirmative-looking
            # substring; it is not independent contradictory evidence.
            if negative and match.start() < negative.end() and match.end() > negative.start():
                continue
            weak = bool(_match(r"\b(?:nie|not|brak|bez)\b", text) or _match(_UNCERTAIN, text))
            if negative:
                weak = bool(_match(_UNCERTAIN, text))
            result.append(
                _evidence(True, kind, text, "parking.offer_attached", weak=weak, **details)
            )
    return result or [_evidence(None, kind, text, "parking.unspecific_mention", weak=True)]


_YEAR_RULES = (
    (
        "construction",
        r"\b(?:rok\s+budowy|construction\s+year|year\s+built)\s*[:=-]?\s*(\S+)",
        "year.label",
    ),
    ("construction", r"\b(?:wybudowan\w*|zbudowan\w*)\s+w\s+(\S+)", "year.completed"),
    ("construction", r"\b(?:budynek|dom|blok)\s+z\s+(\S+)\s*(?:r\b|roku\b)", "year.building_from"),
    ("construction", r"\bbuilt\s+in\s+(\S+)", "year.completed_en"),
    (
        "delivery",
        r"\b(?:termin\s+oddania|rok\s+oddania|planowan\w*\s+oddani\w*|"
        r"oddani\w*\s+do\s+u[zż]ytku|delivery\s+year)\s*[:=-]?\s*"
        r"(?:(?:w|na)\s+)?(?:(?:[1-4]|[iv]+)\s*(?:kwarta[łl]|kw\.)\s+)?(\S+)",
        "year.delivery",
    ),
    (
        "renovation",
        r"\b(?:rok\s+remontu|remont\w*\s+(?:w|z)|renovated\s+in)\s*"
        r"[:=-]?\s*(\S+)",
        "year.renovation_only",
    ),
    (
        "modernization",
        r"\b(?:modernizacj\w*|termomodernizacj\w*)\s+(?:w\s+)?(\S+)",
        "year.modernization_only",
    ),
)


def year_evidence(text, kind, as_of_year):
    result = []
    for category, pattern, rule in _YEAR_RULES:
        for match in re.finditer(pattern, text, re.I):
            token = match[1].rstrip(".,;)")
            valid = bool(re.fullmatch(r"\d{4}", token))
            year = int(token) if valid else None
            valid = valid and 1800 <= year <= as_of_year + 10
            planned = category == "delivery" or bool(_match(_UNCERTAIN, text))
            qualified = bool(_match(r"\b(?:nie|not|lub|albo|or|oko[łl]o|circa)\b", text))
            eligible = (
                valid
                and category == "construction"
                and not planned
                and not qualified
                and year <= as_of_year
            )
            result.append(
                _evidence(
                    year if valid else None,
                    kind,
                    text,
                    rule,
                    weak=not eligible,
                    year_kind=category,
                    planned=planned,
                    future=valid and year > as_of_year,
                    plausible=valid,
                    target="construction_year" if eligible else None,
                )
            )
    return result


_CONDITION_PHRASES = re.compile(
    r"\bstan(?:ie)?\s+(?:dewelopersk|developersk)(?:i|im)\b|"
    r"\bdo\s+wyko[nń]czenia\b|"
    r"\bpo\s+(?:generalnym\s+)?remoncie\b|\bwyremontowan\w*\b|"
    r"\bgotow\w*\s+do\s+(?:zamieszkania|wej[sś]cia)\b|"
    r"\bbardzo\s+dobry\s+stan\b|"
    r"\b(?:do\s+(?:generalnego\s+)?remontu|wymaga\s+remontu|do\s+adaptacji)\b|"
    r"\bstan\s+surowy(?:\s+otwarty|\s+zamkni[eę]ty)?\b|"
    r"\bwysoki\s+standard\b|"
    r"\b(?:developer\s+standard|fully\s+renovated|needs\s+renovation|"
    r"modern\s+(?:interior|condition))\b",
    re.I,
)


def condition_evidence(text, kind):
    result = []
    for match in _CONDITION_PHRASES.finditer(text):
        phrase = match[0]
        normalized = classify_property_condition(phrase).value
        if _match(r"^wymaga\s+remontu$", phrase):
            normalized = "needs_renovation"
        if (
            normalized == "unknown"
            and developer_standard_match(text)
            and (_match(r"do\s+wyko[nń]czenia", phrase))
        ):
            normalized = "developer_standard"
        english = {
            "developer standard": "developer_standard",
            "fully renovated": "fully_renovated",
            "needs renovation": "needs_renovation",
            "modern interior": "modern",
            "modern condition": "modern",
        }
        normalized = english.get(phrase.casefold(), normalized)
        prefix = text[max(0, match.start() - 35) : match.start()]
        weak = normalized == "unknown" or bool(
            _match(_UNCERTAIN, text)
            or _match(_PARTIAL, text)
            or _match(r"\b(?:nie|not|bez)\b", prefix)
            or _match(r"\b(?:lub|albo|or)\b", text)
        )
        result.append(
            _evidence(
                normalized,
                kind,
                text,
                "condition.explicit_phrase",
                weak=weak,
                matched_phrase=phrase,
            )
        )
    if not result and _match(
        r"\b(?:now[eya]\s+(?:budownictwo|mieszkanie|dom)|"
        r"new\s+build|rynek\s+pierwotny)\b",
        text,
    ):
        result.append(_evidence(None, kind, text, "condition.new_build_unspecified", weak=True))
    return result


def extract(text, kind, as_of_year):
    """Retain separate evidence clauses; never let first-match precedence hide conflicts."""
    result = {name: [] for name in ("parking", "year", "condition")}
    for clause in re.split(r"[\n;!]+|(?<=[.?])\s+", text or ""):
        clause = " ".join(clause.split())
        if not clause:
            continue
        result["parking"].extend(parking_evidence(clause, kind))
        result["year"].extend(year_evidence(clause, kind, as_of_year))
        result["condition"].extend(condition_evidence(clause, kind))
    return result
