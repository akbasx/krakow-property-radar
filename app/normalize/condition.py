"""Conservative Polish property-condition normalization."""

import re

from app.models.property_listing import PropertyCondition

_NEEDS_RENOVATION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bdo\s+generalnego\s+remontu\b", re.IGNORECASE),
    re.compile(r"\bdo\s+remontu\b", re.IGNORECASE),
    re.compile(r"\bdo\s+adaptacji\b", re.IGNORECASE),
    re.compile(r"\bstan\s+surowy(?:\s+otwarty|\s+zamkni[eę]ty)?\b", re.IGNORECASE),
)
_FULLY_RENOVATED_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bpo\s+generalnym\s+remoncie\b", re.IGNORECASE),
    re.compile(r"\bpo\s+remoncie\b", re.IGNORECASE),
    re.compile(r"\bwyremontowan\w*\b", re.IGNORECASE),
    re.compile(r"\bgotow\w*\s+do\s+zamieszkania\b", re.IGNORECASE),
    re.compile(r"\bgotow\w*\s+do\s+wejścia\b", re.IGNORECASE),
    re.compile(r"\bbardzo\s+dobry\s+stan\b", re.IGNORECASE),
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


def classify_property_condition(text: str | None) -> PropertyCondition:
    """Return a normalized condition only when Polish wording is explicit."""

    if not text:
        return PropertyCondition.UNKNOWN
    normalized = " ".join(text.split())
    if developer_standard_match(normalized):
        return PropertyCondition.DEVELOPER_STANDARD
    if _matches_any(normalized, _FULLY_RENOVATED_PATTERNS):
        return PropertyCondition.FULLY_RENOVATED
    if _matches_any(normalized, _NEEDS_RENOVATION_PATTERNS):
        return PropertyCondition.NEEDS_RENOVATION
    if _matches_any(normalized, _MODERN_PATTERNS):
        return PropertyCondition.MODERN
    return PropertyCondition.UNKNOWN


def effective_property_condition(
    *,
    explicit: PropertyCondition | None,
    title: str,
    description: str | None = None,
) -> PropertyCondition:
    """Prefer explicit facts, correcting the legacy NEW/developer-finish conflict."""

    text = " ".join(value for value in (title, description) if value)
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
