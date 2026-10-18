"""Frozen shortlist evidence and unchanged local proposal/decision contracts."""

import json
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.database import ListingRepository, create_database_engine, initialize_database
from app.database.conversion import record_to_listing
from app.database.models import ListingRecord, ManualListingEnrichment
from app.enrichment_proposal import Confidence, propose
from app.manual_enrichment import effective_listing, save_manual_facts
from app.recommendations.candidate_decision import candidate_decision
from app.recommendations.formatter import format_top20_candidate
from tests.test_candidate_decision import candidate

FROZEN = json.loads((Path(__file__).parent / "fixtures" / "top20_condition_20261019.json")
                    .read_text(encoding="utf-8"))


@pytest.mark.parametrize("home", FROZEN, ids=lambda h: str(h["listing_id"]))
def test_frozen_teasers_do_not_supply_a_condition_fact(tmp_path, home):
    file = tmp_path / f"{home['listing_id']}.txt"
    file.write_text(home["title"] + "\n" + (home["description"] or ""), encoding="utf-8")
    proposal = propose(home["listing_id"], file)
    assert proposal.applicable({"condition"}) == {}


@pytest.mark.parametrize("text, expected", [
    ("Mieszkanie po generalnym remoncie.", "fully_renovated"),
    ("Apartment modern interior.", "modern"),
    ("Mieszkanie do generalnego remontu.", "needs_renovation"),
    ("Stan mieszkania: deweloperski.", "developer_standard"),
])
def test_explicit_whole_unit_conditions_use_existing_categories(tmp_path, text, expected):
    file = tmp_path / "1.txt"
    file.write_text(text, encoding="utf-8")
    fact = propose(1, file).facts["condition"]
    assert fact.value == expected and fact.confidence is Confidence.HIGH


@pytest.mark.parametrize("text", [
    "Wysoki standard.",
    "Lokal w wysokim standardzie.",
    "Mieszkanie gotowe do zamieszkania.",
    "Mieszkanie zadbane, po odświeżeniu.",
    "Kuchnia po generalnym remoncie.",
    "Łazienka po remoncie.",
    "Budynek po generalnym remoncie.",
    "Elewacja i dach po remoncie.",
    "Mieszkanie z nowymi meblami.",
    "Nowe mieszkanie. Rok budowy: 2026.",
    "Mieszkanie. Zdjęcia przedstawiają wizualizację.",
    "Nowa inwestycja dewelopera.",
    "Mieszkanie do odświeżenia.",
    "Nowoczesne osiedle mieszkaniowe.",
    "Mieszkanie w stanie surowym zamkniętym lub deweloperskim.",
    "Mieszkanie po generalnym remoncie. Stan deweloperski.",
])
def test_insufficient_partial_or_conflicting_condition_stays_unapplied(tmp_path, text):
    file = tmp_path / "1.txt"
    file.write_text(text, encoding="utf-8")
    assert propose(1, file).applicable({"condition"}) == {}


def test_manual_condition_override_is_authoritative(tmp_path):
    engine = create_database_engine(f"sqlite:///{tmp_path / 'inventory.db'}")
    initialize_database(engine)
    repository = ListingRepository(sessionmaker(engine, expire_on_commit=False))
    repository.upsert_observation(candidate(condition=None).listing)
    try:
        with repository.session_factory.begin() as session:
            save_manual_facts(session, 1, {"condition": "modern"}, allow_overwrite=False)
        with repository.session_factory.begin() as session:
            accepted, conflicts = save_manual_facts(
                session, 1, {"condition": "developer_standard"}, allow_overwrite=False,
            )
            assert accepted == {} and conflicts == {"condition": "modern"}
            source = session.get(ListingRecord, 1)
            assert source.condition is None
            effective = effective_listing(session, source, record_to_listing(source))
            assert effective.condition == "modern"
            assert session.scalar(select(ManualListingEnrichment)).condition == "modern"
    finally:
        engine.dispose()


@pytest.mark.parametrize("condition", ["modern", "fully_renovated"])
def test_verified_finished_condition_removes_only_the_condition_blocker(condition):
    unknown = candidate(condition=None)
    resolved = candidate(condition=condition)
    before, after = candidate_decision(unknown), candidate_decision(resolved)
    assert before.recommendation == "VERIFY_FIRST"
    assert after.recommendation == "BOOK_VIEWING"
    assert resolved.buyer_assessment.ranking_score > unknown.buyer_assessment.ranking_score
    assert not any("unit condition" in q for q in after.questions)
    assert "Unknown" not in format_top20_candidate(resolved, rank=1, total=20)
    # Year uncertainty still blocks viewing; resolved condition is not a shortcut.
    remaining = candidate_decision(candidate(condition=condition, construction_year=None))
    assert remaining.recommendation == "VERIFY_FIRST"
    assert not any("unit condition" in q for q in remaining.questions)


def test_unknown_condition_has_one_seller_question_and_no_missing_data_red_flag():
    result = candidate_decision(candidate(condition=None, admin_fee_pln_month=None))
    assert sum("unit condition" in q for q in result.questions) == 1
    assert not any("unknown" in caution.casefold() for caution in result.cautions)


@pytest.mark.parametrize("condition", ["needs_renovation", "developer_standard"])
def test_known_unfinished_condition_still_requires_scope_verification(condition):
    result = candidate_decision(candidate(condition=condition))
    assert result.recommendation == "VERIFY_FIRST"
    assert not any("actual unit condition" in q for q in result.questions)
    assert any("work remains" in q for q in result.questions)
