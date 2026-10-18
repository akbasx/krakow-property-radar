"""A new explicitly sealed batch cannot inherit the historical authorization."""

import copy

import pytest

from scripts import enrichment_data as e
from scripts import remediation_data as d


def reviewed():
    review = {
        "listing_id": 1, "source": "otodom", "source_listing_id": "IDtest",
        "expected_url": "https://www.otodom.pl/pl/oferta/test-IDtest",
        "field": "parking", "target_column": "has_parking",
        "expected_current_value": None, "proposed_value": True,
        "confidence": "HIGH", "evidence_type": ["stored.title"],
        "evidence_summary": ["Mieszkanie z garażem"],
        "extraction_rule": ["parking.offer_attached"],
        "evidence": [{"value": True, "confidence": "HIGH",
                      "excerpt": "Mieszkanie z garażem",
                      "extraction_rule": "parking.offer_attached"}],
        "conflicting_evidence": [],
        "reviewed_parking_metadata": [{"parking_type": "garage", "payment": "unspecified"}],
        "review_disposition": "APPROVE", "reviewer_rationale": "Explicit unit attachment",
        "evidence_state_guard": {
            "columns": ["title", "description", "parking_description"],
            "sha256": "bound-text-hash", "require_same_assertion_scope": True,
        },
        "manual_state_guard": {
            "require_no_target_override_on_any_member": True,
            "member_states": [{"listing_id": 1, "row_present": False}],
        },
        "cluster_state_guard": {
            "cluster_ids": [], "member_listing_ids": [1], "membership_rows_sha256": "hash",
            "known_target_facts": [], "require_membership_and_target_facts_unchanged": True,
            "no_member_or_representative_write": True,
        },
    }
    return [e.convert(review)]


def test_new_batch_requires_its_own_exact_digest_count_and_field_counts():
    entries = reviewed()
    scope = {"review_sha256": d.digest([x["review"] for x in entries]), "required_count": 1,
             "expected_counts": {"parking": 1, "year": 0, "condition": 0}}
    with pytest.raises(d.Stop):
        e.validate_entries(entries)
    e.validate_entries(entries, **scope)
    for changes in ({"review_sha256": "wrong"}, {"required_count": 2},
                    {"expected_counts": {"parking": 0, "year": 1, "condition": 0}}):
        with pytest.raises(d.Stop):
            e.validate_entries(entries, **(scope | changes))
    changed = copy.deepcopy(entries)
    changed[0]["review"]["reviewer_rationale"] = "Altered after sealing"
    with pytest.raises(d.Stop):
        e.validate_entries(changed, **scope)
    with pytest.raises(d.Stop):
        e.validate_entries(entries * 2, **(scope | {"required_count": 2}))


def test_parking_quote_is_bound_to_the_sealed_fact_and_cannot_replace_existing_text():
    entry = reviewed()[0]
    review = entry["review"] | {"parking_description_update": {
        "expected_old": None, "new": "Mieszkanie z garażem",
    }}
    entries = [e.convert(review)]
    executable = e._with_parking_quotes(entries)
    assert [x["field"] for x in executable] == ["has_parking", "parking_description"]
    e._validate_executable(executable[1])
    with pytest.raises(d.Stop):
        e._validate_executable(executable[1] | {"new": "Different quote"})
    for update in ({"expected_old": "Verified original text", "new": "Mieszkanie z garażem"},
                   {"expected_old": None, "new": "Invented quotation"}):
        with pytest.raises(d.Stop):
            e.validate_review(review | {"parking_description_update": update})
