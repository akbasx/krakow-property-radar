from types import SimpleNamespace

import pytest

from app.monitoring.manual_enrichment import _render


def _listing(parking, address="Source address"):
    return SimpleNamespace(
        id=1,
        has_parking=parking,
        construction_year=None,
        street=address,
        condition=None,
        floor=None,
        has_balcony=None,
        has_terrace=None,
        has_garden=None,
    )


def _manual(parking, address=None):
    return SimpleNamespace(
        parking_status=parking,
        construction_year=None,
        address=address,
        condition=None,
        floor=None,
        elevator=None,
        balcony=None,
        terrace=None,
        garden=None,
        garden_legal_status=None,
        notes=None,
    )


@pytest.mark.parametrize(
    ("source_parking", "manual_parking"),
    [(True, "confirmed"), (False, "not_available"), (None, "confirmed")],
)
def test_parking_semantic_equivalence_does_not_conflict(source_parking, manual_parking) -> None:
    assert "CONFLICTS\nNone" in _render(_listing(source_parking), _manual(manual_parking))


@pytest.mark.parametrize(
    ("source_parking", "manual_parking"),
    [(True, "not_available"), (False, "confirmed")],
)
def test_parking_semantic_disagreement_conflicts(source_parking, manual_parking) -> None:
    assert "CONFLICTS\nparking" in _render(_listing(source_parking), _manual(manual_parking))


def test_address_conflict_behavior_is_unchanged() -> None:
    output = _render(_listing(True, "Partial address"), _manual("confirmed", "Exact address"))

    assert "CONFLICTS\naddress" in output
    assert "parking" not in output.split("CONFLICTS\n", 1)[1]


def test_rendering_does_not_mutate_source_or_manual_facts() -> None:
    listing = _listing(True)
    manual = _manual("confirmed")
    source_before = vars(listing).copy()
    manual_before = vars(manual).copy()

    _render(listing, manual)

    assert vars(listing) == source_before
    assert vars(manual) == manual_before
