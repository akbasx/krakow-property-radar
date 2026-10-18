"""Conservative Polish property-condition normalization."""

import re

from app.models.property_listing import PropertyCondition

_NEEDS_RENOVATION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bdo\s+generalnego\s+remontu\b", re.IGNORECASE),
    re.compile(r"\bdo\s+remontu\b", re.IGNORECASE),
    re.compile(r"\bwymaga\s+remontu\b", re.IGNORECASE),
)
_FULLY_RENOVATED_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bpo\s+generalnym\s+remoncie\b", re.IGNORECASE),
    re.compile(r"\bpo\s+remoncie\b", re.IGNORECASE),
    re.compile(r"\bwyremontowan\w*\b", re.IGNORECASE),
)
_MODERN_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bwysoki\s+standard\b", re.IGNORECASE),
)
_DEVELOPER_STANDARD = re.compile(r"\b(?:dewelopersk|developersk)(?:i|im)\b", re.I)
_UNFINISHED = re.compile(r"\bdo\s+wyko[ńn]czenia\b", re.I)
_NEW_UNIT_CONTEXT = re.compile(
    r"\b(?:now(?:e|y|a|ego|ym)|rynek\s+pierwotny|deweloper\w*)\b", re.I
)
_UNIT_CONTEXT = re.compile(r"\b(?:mieszkan\w*|lokal\w*|apartament\w*|dom\w*)\b", re.I)


def developer_standard_match(text: str) -> re.Match[str] | None:
    """Recognize explicit developer finish, not building age or primary market alone."""

    if match := _DEVELOPER_STANDARD.search(text):
        return match
    if _NEW_UNIT_CONTEXT.search(text) and _UNIT_CONTEXT.search(text):
        return _UNFINISHED.search(text)
    return None


def classify_property_condition(
    text: str | None, *, require_unit_scope: bool = True,
) -> PropertyCondition:
    """Return a normalized condition only when Polish wording is explicit."""

    if not text:
        return PropertyCondition.UNKNOWN
    if developer_standard_match(text) and re.search(
        r"\b(?:ssz|sso|stan\s+surowy)\b", text, re.I
    ):
        return PropertyCondition.UNKNOWN
    # Renovating a kitchen, roof or building does not establish unit condition.
    # Conflicting clauses and hypothetical/negated finish stay unknown.
    clauses = re.split(r"[;\n!|]+|(?<=[.?])\s+", text)
    values = set()
    for clause in clauses:
        if re.search(r"\b(?:kuchni\w*|łazienk\w*|dach\w*|elewacj\w*|"
                     r"klatk\w*|budyn\w*|blok\w*|kamienic\w*|poddasz\w*|strych\w*|"
                     r"pokój|sypialni\w*)\b", clause, re.I):
            continue
        if re.search(r"\b(?:nie|bez|planowan\w*|będzie|będą|zostanie|zostaną|gdyby)\b|\?",
                     clause, re.I):
            continue
        if developer_standard_match(clause):
            values.add(PropertyCondition.DEVELOPER_STANDARD)
        if _matches_any(clause, _FULLY_RENOVATED_PATTERNS) and (
            not require_unit_scope or _UNIT_CONTEXT.search(clause)
        ):
            values.add(PropertyCondition.FULLY_RENOVATED)
        if _matches_any(clause, _NEEDS_RENOVATION_PATTERNS):
            values.add(PropertyCondition.NEEDS_RENOVATION)
        if _matches_any(clause, _MODERN_PATTERNS) and (
            not require_unit_scope or _UNIT_CONTEXT.search(clause)
        ) and not (
            re.search(r"\b(?:architektur|agencj|usług|obsług)\w*\b", clause, re.I)
            and not re.search(r"\b(?:wnętrz\w*|wykończ\w*)\b", clause, re.I)
        ):
            values.add(PropertyCondition.MODERN)
    if len(values) != 1:
        return PropertyCondition.UNKNOWN
    return next(iter(values))


def effective_property_condition(
    *,
    explicit: PropertyCondition | None,
    title: str,
    description: str | None = None,
) -> PropertyCondition:
    """Prefer explicit facts, correcting the legacy NEW/developer-finish conflict."""

    text = "\n".join(value for value in (title, description) if value)
    classified = classify_property_condition(text)
    # Historical classifiers mapped developer finish to NEW. The current parser
    # no longer does, but persisted observations still carry that legacy value.
    # Limit this correction to NEW; verified modern/renovated overrides survive.
    if explicit is PropertyCondition.NEW and classified is PropertyCondition.DEVELOPER_STANDARD:
        return PropertyCondition.DEVELOPER_STANDARD
    if (
        explicit is PropertyCondition.NEW
        and classified is PropertyCondition.UNKNOWN
        and re.search(r"\bnow(?:y|a|ego|ym)\b", text, re.IGNORECASE)
    ):
        return PropertyCondition.UNKNOWN
    if explicit is not None and explicit is not PropertyCondition.UNKNOWN:
        return explicit
    return classified


def _matches_any(text: str, patterns: tuple[re.Pattern[str], ...]) -> bool:
    return any(pattern.search(text) for pattern in patterns)
