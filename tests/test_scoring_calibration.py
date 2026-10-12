"""Purchase-priority comparisons, affordability guards and data preservation."""

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.analytics.market_benchmark import EvidenceQuality, RelativeLabel
from app.config_loader import load_search_profile
from app.database import ListingRepository, create_database_engine, initialize_database
from app.database.models import ListingRecord, ManualListingEnrichment
from app.filters import FilterDecision, HardFilterEngine
from app.models.property_listing import PropertyCondition, PropertyListing
from app.monitoring.rescore import rescore_repository
from app.normalize.parking import assess_parking
from app.scoring import BuyerAssessmentService, OpportunityScorer

PROFILE = load_search_profile(Path(__file__).resolve().parents[1] / "config/search_profile.yaml")


def listing(**changes):
    return PropertyListing.model_validate({
        "source": "test", "source_listing_id": "home", "url": "https://example.invalid/home",
        "title": "Purchase candidate", "transaction_type": "sale", "property_type": "apartment",
        "market_type": "secondary", "city": "Kraków", "district": "Dębniki",
        "price_pln": 750_000, "area_m2": 80.0, "rooms": 3, "has_parking": True,
        "construction_year": 2020, "condition": "modern", "has_garden": False,
        "has_terrace": False, "has_balcony": False,
        "fetched_at": datetime(2026, 10, 12, tzinfo=UTC), **changes,
    })


def scores(value):
    filtered = HardFilterEngine(PROFILE).evaluate(value)
    opportunity = OpportunityScorer(PROFILE).score(value, filtered)
    assessment = BuyerAssessmentService(PROFILE).assess(value, filtered, opportunity, None)
    return opportunity, assessment


@pytest.mark.parametrize("changes", [
    {"price_pln": 900_001}, {"area_m2": 59.9}, {"has_parking": False},
    {"transaction_type": "rent"},
])
def test_hard_purchase_constraints(changes):
    assert HardFilterEngine(PROFILE).evaluate(listing(**changes)).decision is FilterDecision.REJECT


def test_confirmed_parking_dominates_otherwise_identical_unknown_parking():
    known, known_buyer = scores(listing())
    unknown, unknown_buyer = scores(listing(has_parking=None))
    assert known.score > unknown.score
    assert known_buyer.ranking_score > unknown_buyer.ranking_score
    assert not unknown.shortlisted
    assert unknown_buyer.confidence.value == "LOW"
    assert unknown_buyer.recommendation_class.value != "STRONG_CANDIDATE"


@pytest.mark.parametrize("description", ["Parking przy ulicy", "Parking publiczny w pobliżu"])
def test_public_parking_is_reviewed_without_overwriting_raw_fact(description):
    value = listing(parking_description=description)
    assert value.has_parking is True
    assert HardFilterEngine(PROFILE).evaluate(value).decision is FilterDecision.REVIEW
    opportunity, assessment = scores(value)
    assert not opportunity.shortlisted
    assert "Verified parking" not in assessment.positives


def test_generic_parking_flag_cannot_turn_nearby_public_parking_into_private_parking():
    value = listing(
        parking_description="parking", description="Publiczny parking w pobliżu budynku"
    )
    assert HardFilterEngine(PROFILE).evaluate(value).decision is FilterDecision.REVIEW
    assert not scores(value)[0].shortlisted
    private = listing(
        description="Prywatne miejsce postojowe w cenie. Publiczny parking w pobliżu."
    )
    assert assess_parking(private).available is True


@pytest.mark.parametrize("amount,text", [
    (50_000, "Miejsce postojowe dodatkowo płatne 50 000 zł"),
    (50_000, "Garaż dodatkowo płatny 50.000 PLN"),
    (50_000, "Optional garage, additional price 50,000 PLN"),
    (1_500, "Garaż dodatkowo płatny 1,5 tys. zł"),
    (1, "miejsce postojowe garażu w cenie promocyjnej za 1 złoty!"),
    (100_000, "Istnieje możliwość zakupu garażu w cenie 100 000 zł"),
])
def test_only_explicit_parking_quotes_affect_affordability(amount, text):
    value = listing(description=text)
    parsed = assess_parking(value)
    assert parsed.extra_pln == amount
    assert parsed.effective_price(value) == value.price_pln + amount
    assert value.price_pln == 750_000 and value.has_parking is True


def test_mandatory_parking_cost_obeys_total_budget_cap():
    value = listing(price_pln=880_000, description="Obowiązkowy zakup garażu 30 000 zł")
    result = HardFilterEngine(PROFILE).evaluate(value)
    assert result.decision is FilterDecision.REJECT
    assert any("mandatory parking" in r for r in result.reasons)
    assert not any("Optional" in r for r in result.reasons)


def test_optional_parking_remains_optional_but_over_budget_needs_review():
    value = listing(price_pln=900_000, description="Możliwość zakupu garażu w cenie 100 000 zł")
    parsed = assess_parking(value)
    assert parsed.optional and not parsed.mandatory
    assert HardFilterEngine(PROFILE).evaluate(value).decision is FilterDecision.REVIEW
    opportunity, assessment = scores(value)
    assert not opportunity.shortlisted
    assert assessment.recommendation_class.value != "STRONG_CANDIDATE"
    assert any("1,000,000 PLN" in c for c in assessment.cautions)


def test_included_parking_does_not_add_the_property_price_again():
    value = listing(description="Garaż w cenie mieszkania 750 000 zł")
    assert assess_parking(value).extra_pln == 0
    assert HardFilterEngine(PROFILE).evaluate(value).decision is FilterDecision.MATCH


def test_included_parking_does_not_capture_an_unrelated_nearby_price():
    value = listing(
        parking_description="Parking w cenie",
        description="Mieszkanie na sprzedaż 750 000 zł",
    )
    assert assess_parking(value).extra_pln == 0


def test_labelled_garage_quote_is_a_cost_but_unrelated_storage_quote_is_not():
    assert assess_parking(listing(parking_description="Garaż: 40 000 zł")).extra_pln == 40_000
    value = listing(description="Parking w cenie. Komórka dodatkowo płatna 30 000 zł")
    assert assess_parking(value).extra_pln == 0


def test_unquoted_or_conflicting_parking_charge_is_not_invented():
    for text in (
        "Garaż dodatkowo płatny, cena do ustalenia",
        "Garaż dodatkowo płatny 30 000 zł lub miejsce parkingowe 20 000 zł",
    ):
        value = listing(description=text)
        parsed = assess_parking(value)
        assert parsed.cost_unknown and parsed.extra_pln == 0
        assert HardFilterEngine(PROFILE).evaluate(value).decision is FilterDecision.REVIEW
        assert not scores(value)[0].shortlisted


@pytest.mark.parametrize("text", [
    "Opcjonalny wynajem garażu 500 zł miesięcznie", "Wynajem garażu 500 zł miesięcznie",
])
def test_monthly_parking_lease_is_not_fabricated_as_a_one_time_purchase(text):
    value = listing(description=text)
    parsed = assess_parking(value)
    assert parsed.cost_unknown and parsed.extra_pln == 0
    assert HardFilterEngine(PROFILE).evaluate(value).decision is FilterDecision.REVIEW


def test_paid_parking_reduces_headroom_even_when_purchase_is_affordable():
    included, _ = scores(listing(price_pln=830_000, parking_description="Parking w cenie"))
    paid, _ = scores(listing(
        price_pln=830_000, parking_description="Garaż dodatkowo płatny 50 000 zł"
    ))
    assert paid.score < included.score


def test_parking_cache_never_reuses_changed_price_or_evidence():
    value = listing(parking_description="Garaż: 40 000 zł")
    first = assess_parking(value)
    changed = assess_parking(value.model_copy(update={"price_pln": 800_000}))
    assert "790,000 PLN" in first.cautions[0]
    assert "840,000 PLN" in changed.cautions[0]
    public = assess_parking(value.model_copy(update={"parking_description": "Parking publiczny"}))
    assert public.available is None


@pytest.mark.parametrize("finished", [PropertyCondition.MODERN, PropertyCondition.FULLY_RENOVATED])
def test_finished_condition_outranks_unfinished_and_major_renovation(finished):
    ready, buyer = scores(listing(condition=finished))
    developer, dev_buyer = scores(listing(condition="developer_standard"))
    renovation, _ = scores(listing(condition="needs_renovation"))
    assert ready.score > developer.score > renovation.score
    assert buyer.ranking_score > dev_buyer.ranking_score
    assert dev_buyer.recommendation_class.value != "STRONG_CANDIDATE"
    assert any("finishing required" in c for c in dev_buyer.cautions)


def test_older_renovated_home_can_compete_with_newer_finished_home():
    older, old_buyer = scores(listing(construction_year=1930, condition="fully_renovated"))
    newer, new_buyer = scores(listing(construction_year=2020, condition="fully_renovated"))
    unfinished, _ = scores(listing(construction_year=2020, condition="developer_standard"))
    assert newer.score > older.score > unfinished.score
    assert new_buyer.ranking_score > old_buyer.ranking_score >= 75


def test_future_year_is_not_completed_construction_or_finished_condition():
    _, buyer = scores(listing(construction_year=2027, condition=None))
    assert buyer.detected_condition is PropertyCondition.UNKNOWN
    assert not any("Built 2027" in r for r in buyer.positives)
    assert buyer.recommendation_class.value != "STRONG_CANDIDATE"
    assert any("Future construction year" in c for c in buyer.cautions)


def test_preferred_area_alias_and_southwest_preference_are_not_quality_claims():
    preferred, _ = scores(listing(district="Dzielnica VIII Dębniki"))
    southern, _ = scores(listing(district="Skotniki"))
    ordinary, _ = scores(listing(district="Krowodrza"))
    assert preferred.score > southern.score > ordinary.score
    assert not any("better neighborhood" in r.lower() for r in southern.reasons)


def test_outside_city_needs_independent_value_compensation():
    city, _ = scores(listing(city="Kraków", district=None, price_pln=800_000, area_m2=65.0))
    near, _ = scores(listing(city="Wieliczka", district=None, price_pln=800_000, area_m2=65.0))
    advantage, _ = scores(listing(
        city="Wieliczka", district=None, price_pln=650_000, area_m2=100.0
    ))
    assert city.score > near.score
    assert advantage.score > city.score


def test_public_parking_cannot_be_an_independent_outside_area_fit_signal():
    value = listing(
        city="Myślenice", district=None, has_garden=True, condition=None,
        construction_year=None, parking_description="Parking publiczny", price_pln=600_000,
    )
    filtered = HardFilterEngine(PROFILE).evaluate(value)
    opportunity = OpportunityScorer(PROFILE).score(value, filtered)
    context = SimpleNamespace(
        evidence_quality=EvidenceQuality.HIGH,
        relative_label=RelativeLabel.LOWER_THAN_KNOWN_MEDIAN, sensitivity_material=False,
    )
    buyer = BuyerAssessmentService(PROFILE).assess(value, filtered, opportunity, context)
    assert not buyer.value_compensation_applied


def test_outdoor_order_and_combined_bonus_avoid_correlated_inflation():
    base = scores(listing())[0].score
    garden = scores(listing(has_garden=True))[0].score
    terrace = scores(listing(has_terrace=True))[0].score
    balcony = scores(listing(has_balcony=True))[0].score
    all_features = scores(listing(has_garden=True, has_terrace=True, has_balcony=True))[0].score
    assert garden > terrace > balcony > base
    assert all_features - base < (garden - base) + (terrace - base) + (balcony - base)


def test_unrestricted_rooms_and_deterministic_scores():
    one = scores(listing(rooms=1))
    five = scores(listing(rooms=5))
    assert one == five == scores(listing(rooms=1))


def test_cheap_large_unknown_stock_is_not_a_finished_top_recommendation():
    ready, ready_buyer = scores(listing(price_pln=700_000))
    unknown, unknown_buyer = scores(listing(
        price_pln=199_000, area_m2=208.29, construction_year=None, condition=None
    ))
    assert ready.score > unknown.score
    assert ready_buyer.ranking_score > unknown_buyer.ranking_score
    assert unknown_buyer.recommendation_class.value != "STRONG_CANDIDATE"
    assert not any("below market" in r.lower() for r in unknown.reasons)


def test_rescore_uses_verified_manual_facts_without_changing_raw_listing(tmp_path):
    engine = create_database_engine(f"sqlite:///{tmp_path / 'scores.db'}")
    initialize_database(engine)
    repository = ListingRepository(sessionmaker(engine, expire_on_commit=False))
    repository.upsert_observation(listing())
    with repository.session_factory.begin() as session:
        record = session.scalar(select(ListingRecord))
        session.add(ManualListingEnrichment(
            listing_id=record.id, parking_status="not_available",
            verified_at=datetime.now(UTC), updated_at=datetime.now(UTC),
        ))
    summary = rescore_repository(repository, HardFilterEngine(PROFILE))
    assert summary.rejected == 1
    with repository.session_factory() as session:
        record = session.scalar(select(ListingRecord))
        assert record.has_parking is True and record.price_pln == 750_000
        assert record.opportunity_score is None and not record.is_shortlisted
    engine.dispose()
