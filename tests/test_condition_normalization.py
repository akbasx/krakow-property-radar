"""Regression tests for conservative Polish condition normalization."""

import pytest

from app.models.property_listing import PropertyCondition
from app.normalize import classify_property_condition, effective_property_condition


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("po remoncie", PropertyCondition.FULLY_RENOVATED),
        ("wyremontowane mieszkanie", PropertyCondition.FULLY_RENOVATED),
        ("gotowe do zamieszkania", PropertyCondition.FULLY_RENOVATED),
        ("wysoki standard", PropertyCondition.MODERN),
        ("nowe mieszkanie", PropertyCondition.UNKNOWN),
        ("stan deweloperski", PropertyCondition.DEVELOPER_STANDARD),
        ("w stanie deweloperskim", PropertyCondition.DEVELOPER_STANDARD),
        ("stan developerski", PropertyCondition.DEVELOPER_STANDARD),
        ("nowe mieszkanie do wykończenia", PropertyCondition.DEVELOPER_STANDARD),
        ("nowe budownictwo, rok budowy 2026", PropertyCondition.UNKNOWN),
        ("rynek pierwotny", PropertyCondition.UNKNOWN),
        ("po generalnym remoncie", PropertyCondition.FULLY_RENOVATED),
        ("do remontu", PropertyCondition.NEEDS_RENOVATION),
        ("do generalnego remontu", PropertyCondition.NEEDS_RENOVATION),
        ("poddasze do adaptacji", PropertyCondition.NEEDS_RENOVATION),
        ("stan surowy", PropertyCondition.NEEDS_RENOVATION),
        ("stan surowy otwarty", PropertyCondition.NEEDS_RENOVATION),
        ("stan surowy zamknięty", PropertyCondition.NEEDS_RENOVATION),
    ],
)
def test_explicit_polish_condition_phrases(text: str, expected: PropertyCondition) -> None:
    assert classify_property_condition(text) is expected


def test_positive_renovation_context_wins_over_remont_substring() -> None:
    assert classify_property_condition("mieszkanie po remoncie") is (
        PropertyCondition.FULLY_RENOVATED
    )


def test_ambiguous_condition_stays_unknown() -> None:
    assert classify_property_condition("ładne mieszkanie rodzinne") is (
        PropertyCondition.UNKNOWN
    )


def test_place_name_with_nowy_is_not_treated_as_new_condition() -> None:
    assert classify_property_condition("Leonida Teligi, Os. Nowy Prokocim") is (
        PropertyCondition.UNKNOWN
    )


def test_stale_new_condition_from_nowy_place_name_is_ignored() -> None:
    assert effective_property_condition(
        explicit=PropertyCondition.NEW,
        title="Leonida Teligi, Os. Nowy Prokocim",
    ) is PropertyCondition.UNKNOWN
