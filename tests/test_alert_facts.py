"""Conservative enrichment tests for authorized Gmail alert text."""

import pytest

from app.normalize import extract_alert_facts, useful_layout_details


@pytest.mark.parametrize(
    "text",
    [
        "miejsce parkingowe",
        "miejscem parkingowym",
        "miejsce postojowe",
        "miejscem postojowym",
        "garaż podziemny",
        "parking w cenie",
        "stanowisko postojowe",
    ],
)
def test_explicit_parking_phrases_are_positive(text: str) -> None:
    assert extract_alert_facts(text).parking is True


def test_explicit_missing_parking_is_false_and_garazowa_is_not_parking() -> None:
    assert extract_alert_facts("brak miejsca parkingowego").parking is False
    assert extract_alert_facts("hala garażowa przy ulicy").parking is None


def test_explicit_outdoor_and_layout_details_are_conservative() -> None:
    facts = extract_alert_facts("ogród, taras, balkon oraz loggia")
    assert (facts.garden, facts.terrace, facts.balcony) == (True, True, True)
    assert useful_layout_details(
        "osobna kuchnia, piwnica, komórka lokatorska, dwupoziomowe, winda"
    ) == (
        "Separate kitchen",
        "Basement/cellar",
        "Storage room",
        "Duplex/two-level",
        "Elevator",
    )
    assert extract_alert_facts("parter mieszkania").garden is None
