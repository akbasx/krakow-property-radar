"""Buyer shortlist and comparison presentation stays read-only and factual."""

from dataclasses import replace
from types import SimpleNamespace

from app.models.property_listing import PropertyCondition, PropertyType
from app.recommendations.buyer_comparison import (
    follow_up_questions,
    follow_up_readiness,
    format_buyer_shortlist,
    format_property_comparison,
    select_buyer_shortlist,
)
from app.scoring import BuyerAssessment, RecommendationClass, RecommendationConfidence


def candidate(
    database_id: int,
    recommendation_class: RecommendationClass = RecommendationClass.STRONG_CANDIDATE,
    *,
    parking: bool | None = True,
    year: int | None = 2022,
    condition: PropertyCondition = PropertyCondition.MODERN,
    street: str | None = "Example Street",
    source: str = "otodom",
) -> SimpleNamespace:
    listing = SimpleNamespace(
        source=source,
        source_listing_id=str(database_id),
        title=f"Listing {database_id}",
        property_type=PropertyType.APARTMENT,
        city="Kraków",
        district="Dębniki",
        neighbourhood=None,
        street=street,
        price_pln=800_000 + database_id,
        area_m2=80.0,
        rooms=3,
        price_per_m2_pln=10_000.0,
        has_parking=parking,
        parking_description=None,
        construction_year=year,
        has_garden=None,
        has_terrace=None,
        has_balcony=None,
        floor=2,
        total_floors=4,
        description=None,
    )
    assessment = BuyerAssessment(
        personal_score=80,
        value_adjustment=0,
        confidence=RecommendationConfidence.HIGH,
        ranking_score=80,
        recommendation_class=recommendation_class,
        detected_condition=condition,
        positives=("Kraków location", "Verified parking"),
        cautions=(),
    )
    return SimpleNamespace(
        database_id=database_id,
        listing=listing,
        buyer_assessment=assessment,
        confirmed_cluster_size=1,
        possible_duplicate_ids=(),
        market_context=None,
    )


def test_shortlist_excludes_low_priority_and_preserves_possible_context():
    strong = candidate(1)
    possible = candidate(2, RecommendationClass.WORTH_REVIEWING)
    possible.possible_duplicate_ids = (9,)
    low = candidate(3, RecommendationClass.LOW_PRIORITY)

    entries = select_buyer_shortlist([strong, possible, low], limit=10)

    assert [entry.candidate.database_id for entry in entries] == [1, 2]
    assert "possible duplicate context" in format_buyer_shortlist(entries)


def test_confirmed_duplicate_representative_only_occupies_one_shortlist_slot():
    representative = candidate(1)
    representative.confirmed_cluster_size = 2

    entries = select_buyer_shortlist([representative], limit=10)

    assert len(entries) == 1
    assert "confirmed duplicate cluster representative (2 sources)" in format_buyer_shortlist(
        entries
    )


def test_readiness_and_questions_only_flag_material_unknowns():
    ready = candidate(1)
    unknown = candidate(
        2, parking=None, year=None, condition=PropertyCondition.UNKNOWN, street=None
    )

    assert follow_up_readiness(ready) == "READY_TO_CONTACT"
    assert follow_up_questions(ready) == ()
    assert follow_up_readiness(unknown) == "NEEDS_INFO"
    questions = follow_up_questions(unknown)
    assert any("parking" in question for question in questions)
    assert any("construction year" in question for question in questions)
    assert any("condition" in question for question in questions)
    assert any("street/address" in question for question in questions)


def test_worth_reviewing_with_complete_facts_is_weak_for_now():
    assert follow_up_readiness(candidate(1, RecommendationClass.WORTH_REVIEWING)) == "WEAK_FOR_NOW"


def test_malformed_street_containing_title_is_not_presented_as_verified():
    item = candidate(1, street="Example Street Listing 1")

    assert follow_up_readiness(item) == "NEEDS_INFO"
    assert any("street/address" in question for question in follow_up_questions(item))


def test_developer_standard_shortlist_tradeoff_and_manual_address_are_explicit():
    item = candidate(1, condition=PropertyCondition.DEVELOPER_STANDARD)
    item.listing.street = "Leona Petrażyckiego, Olszyny, Dębniki, Kraków"
    item.buyer_assessment = replace(
        item.buyer_assessment,
        detected_condition=PropertyCondition.DEVELOPER_STANDARD,
        cautions=("Developer standard — interior finishing required",),
    )

    text = format_buyer_shortlist(select_buyer_shortlist([item], limit=1))

    assert "Developer standard — interior finishing required" in text
    assert "Condition unknown" not in text
    assert "Leona Petrażyckiego, Olszyny, Dębniki, Kraków, Dębniki, Kraków" not in text


def test_known_garden_legal_status_suppresses_only_that_question():
    item = candidate(1)
    item.listing.has_garden = True
    item.listing.garden_legal_status = "exclusive_use"

    assert not any("garden" in question for question in follow_up_questions(item))

    item.listing.garden_legal_status = "unknown"
    assert any("garden" in question for question in follow_up_questions(item))


def test_comparison_is_factual_handles_three_candidates_and_declares_no_winner():
    first = candidate(65)
    second = candidate(109, year=2022, street=None, source="nieruchomosci_online")
    third = candidate(63, parking=None)

    text = format_property_comparison([first, second, third])

    assert "DB 65 vs DB 109" in text
    assert "DB 109 vs DB 63" in text
    assert "DB 65 vs DB 63" in text
    assert "Parking: DB 65 confirmed | DB 63 unknown" in text
    assert "Unknown/relevant facts" in text
    assert "does not select an overall winner" in text
    assert "bargain" not in text.casefold()


def test_compare_cli_handles_two_candidates_without_delivery(monkeypatch, capsys):
    from app.monitoring import compare_properties

    first = candidate(65)
    second = candidate(109, street=None)

    class Service:
        def __init__(self, *_args):
            pass

        def buyer_ranking_candidates(self, *, limit):
            assert limit == 10_000
            return [first, second]

    class Engine:
        def dispose(self):
            pass

    monkeypatch.setattr(compare_properties.Path, "is_file", lambda _self: True)
    monkeypatch.setattr(compare_properties, "create_database_engine", lambda _url: Engine())
    monkeypatch.setattr(
        compare_properties,
        "ListingRepository",
        lambda _factory: type("Repository", (), {"session_factory": object()})(),
    )
    monkeypatch.setattr(compare_properties, "load_search_profile", lambda _path: object())
    monkeypatch.setattr(compare_properties, "RecommendationService", Service)
    monkeypatch.setattr(
        compare_properties,
        "BuyerFollowupService",
        lambda _factory: type("Followups", (), {"get_many": lambda _self, _ids: {}})(),
    )
    monkeypatch.setattr(
        compare_properties,
        "BuyerViewingEvaluationService",
        lambda _factory: type("Evaluations", (), {"get_many": lambda _self, _ids: {}})(),
    )

    assert compare_properties.main(["65", "109"]) == 0
    output = capsys.readouterr().out
    assert "DB 65 vs DB 109" in output
    assert "overall winner" in output
