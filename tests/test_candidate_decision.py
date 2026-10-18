"""Decision advice is evidence-derived, source-neutral and never a score/state write."""

from dataclasses import replace
from datetime import UTC, datetime

import pytest

from app.config_loader import load_search_profile
from app.filters import FilterDecision, HardFilterEngine
from app.recommendations.candidate_decision import candidate_decision
from app.recommendations.formatter import format_top20_candidate
from app.recommendations.service import Candidate
from app.scoring import BuyerAssessmentService, OpportunityScorer, RecommendationClass
from app.telegram.top20 import html_units
from tests.test_recommendations import listing


def candidate(**changes):
    values = dict(
        title="Apartment", description=None, price_pln=650000, area_m2=90.0,
        city="Kraków", district="Dębniki", street="ul. Praska", construction_year=2018,
        condition="modern", has_parking=True, parking_description="Parking included in the price",
        floor=4, total_floors=6, elevator=True, admin_fee_pln_month=780,
        ownership_type="full_ownership", building_condition="good", tram_meters=400,
        has_garden=False, has_terrace=False, has_balcony=True,
    )
    values.update(changes)
    home = listing(**values)
    profile = load_search_profile("config/search_profile.yaml")
    filtered = HardFilterEngine(profile).evaluate(home)
    opportunity = OpportunityScorer(profile).score(home, filtered)
    assessment = BuyerAssessmentService(profile).assess(home, filtered, opportunity, None)
    return Candidate(home, opportunity, filtered.decision, datetime.now(UTC),
                     database_id=1, buyer_assessment=assessment)


def test_strong_complete_candidate_and_no_spurious_questions():
    home = candidate()
    before = home.listing.model_dump()
    result = candidate_decision(home)
    assert result.status == "STRONG_CANDIDATE"
    assert result.recommendation == "BOOK_VIEWING"
    assert not result.verification and not result.questions and not result.cautions
    assert 2 <= len(result.strengths) <= 4
    assert result.strengths[0] == "Parking confirmed"
    assert home.listing.model_dump() == before
    card = format_top20_candidate(home, rank=1, total=20)
    assert "VERIFY" not in card and "ASK" not in card and "⚠️" not in card
    assert "BOOK VIEWING" in card and html_units(card) < 2000


@pytest.mark.parametrize("changes, label", [
    ({"has_parking": None, "parking_description": None}, "Parking unknown"),
    ({"parking_description": "Mandatory parking; additional price unverified"}, "Parking terms"),
    ({"condition": None}, "Condition unknown"),
    ({"construction_year": None}, "Construction / completion"),
    ({"floor": 4, "elevator": None}, "Elevator"),
])
def test_critical_checks_precede_secondary_unknowns(changes, label):
    result = candidate_decision(candidate(admin_fee_pln_month=None, **changes))
    assert result.status == "NEEDS_VERIFICATION"
    assert result.recommendation == "VERIFY_FIRST"
    assert result.verification[0].critical
    assert label in result.verification[0].item
    assert len(result.questions) <= 3
    assert not any("unknown" in c.casefold() for c in result.cautions)


@pytest.mark.parametrize("field", ["admin_fee_pln_month", "ownership_type", "building_condition"])
def test_secondary_unknown_does_not_block_viewing(field):
    result = candidate_decision(candidate(**{field: None}))
    assert result.status == "STRONG_CANDIDATE"
    assert result.recommendation == "BOOK_VIEWING"
    assert len(result.questions) == 1
    assert not result.verification[0].critical
    assert not result.cautions


def test_ownership_question_priority_and_known_facts_excluded():
    result = candidate_decision(candidate(ownership_type=None, admin_fee_pln_month=None,
                                          building_condition=None))
    assert result.verification[0].item == "Ownership / KW"
    assert len(result.questions) == 3
    assert not any("parking" in q.casefold() or "floor" in q.casefold() for q in result.questions)
    assert result.recommendation == "BOOK_VIEWING"


@pytest.mark.parametrize("changes, flag, recommendation", [
    ({"condition": "developer_standard"}, "interior finishing required", "VERIFY_FIRST"),
    ({"building_condition": "needs_major_work"}, "Building requires major work", "VERIFY_FIRST"),
    ({"floor": 5, "elevator": False}, "High floor without elevator", "BOOK_VIEWING"),
    ({"admin_fee_pln_month": 2500}, "High stated administrative fee", "BOOK_VIEWING"),
    ({"price_pln": 190000}, "Price/area outlier", "VERIFY_FIRST"),
    ({"title": "Udział w mieszkaniu"}, "Ownership scope", "VERIFY_FIRST"),
    ({"ownership_type": "requires_review"}, "legal form requires review", "VERIFY_FIRST"),
])
def test_evidence_backed_red_flags(changes, flag, recommendation):
    result = candidate_decision(candidate(**changes))
    assert any(flag in caution for caution in result.cautions)
    assert result.recommendation == recommendation


def test_weak_candidate_stays_eligible_and_skip_is_only_advice():
    home = candidate(price_pln=899000, area_m2=61.0, construction_year=1995,
                     condition="needs_renovation", district="Nowa Huta", has_balcony=False)
    assert home.decision is not FilterDecision.REJECT
    result = candidate_decision(home)
    assert result.status == "LOW_PRIORITY"
    assert result.recommendation == "SKIP_FOR_NOW"


def test_existing_review_eligibility_is_watch_without_new_score_cutoffs():
    home = candidate()
    home = replace(home, decision=FilterDecision.REVIEW, buyer_assessment=replace(
        home.buyer_assessment, recommendation_class=RecommendationClass.WORTH_REVIEWING))
    result = candidate_decision(home)
    assert result.status == "VIEWING_CANDIDATE"
    assert result.recommendation == "WATCH"


@pytest.mark.parametrize("source", ["otodom", "olx", "morizon", "gratka",
                                    "nieruchomosci_online", "domiporta"])
@pytest.mark.parametrize("facts", [{}, {"has_parking": None, "parking_description": None},
                                   {"admin_fee_pln_month": None, "ownership_type": None},
                                   {"building_condition": "needs_major_work"}])
def test_equivalent_evidence_ignores_source_identity(source, facts):
    home = candidate(**facts)
    other = replace(home, listing=home.listing.model_copy(update={"source": source}))
    assert candidate_decision(home) == candidate_decision(other)


def test_duplicate_disclosure_and_questions_are_preserved():
    home = replace(candidate(), possible_duplicate_ids=(22,), confirmed_cluster_size=2)
    result = candidate_decision(home, similar_offer_ids=(33,))
    assert any("not confirmed" in c for c in result.cautions)
    assert any("possible same unit" in c for c in result.cautions)
    assert any("Confirmed duplicate representative" in c for c in result.cautions)
    assert "other advertised offer" in result.questions[0]
    card = format_top20_candidate(home, rank=1, total=20, similar_offer_ids=(33,))
    assert "DB 22" in card and "DB 33" in card


def test_conflicting_optional_evidence_is_review_not_missing_data_red_flag():
    home = candidate(buyer_criteria_cautions=("Conflicting admin_fee_pln_month evidence",))
    result = candidate_decision(home)
    assert any("Conflicting" in c.item for c in result.verification)
    assert not result.cautions
    assert result.recommendation == "BOOK_VIEWING"


def test_legal_conflict_requires_verification_without_overwriting_facts():
    home = candidate(buyer_criteria_cautions=("Conflicting ownership_type evidence",))
    result = candidate_decision(home)
    assert result.recommendation == "VERIFY_FIRST"
    assert home.listing.ownership_type == "full_ownership"


def test_parking_cost_and_near_budget_remain_visible():
    home = candidate(price_pln=875000, parking_description="Mandatory garage: 20000 PLN")
    result = candidate_decision(home)
    assert any("total with parking 895,000" in c for c in result.cautions)
    assert "Purchase price nearly consumes budget" in result.cautions
    assert "Useful budget headroom" not in result.strengths


def test_stated_kw_does_not_establish_ownership_or_prompt_a_known_kw_question():
    result = candidate_decision(candidate(ownership_type="land_register_stated"))
    assert result.questions == ("What ownership form is being sold?",)
    assert result.recommendation == "BOOK_VIEWING"
