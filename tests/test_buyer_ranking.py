"""Read-only buyer-ranking report coverage."""

from datetime import UTC, datetime
from types import SimpleNamespace

from app.models.property_listing import PropertyCondition
from app.monitoring.buyer_ranking import format_buyer_ranking
from app.scoring import (
    BuyerAssessment,
    RecommendationClass,
    RecommendationConfidence,
)


def test_report_includes_decision_evidence_and_cluster_context():
    listing = SimpleNamespace(
        source="otodom",
        source_listing_id="123",
        property_type=SimpleNamespace(value="apartment"),
        district="Dębniki",
        city="Kraków",
        title="Home title",
        price_pln=800_000,
        area_m2=80.0,
        price_per_m2_pln=10_000,
        rooms=3,
        has_parking=True,
        construction_year=2020,
    )
    candidate = SimpleNamespace(
        listing=listing,
        database_id=7,
        buyer_assessment=BuyerAssessment(
            personal_score=74,
            value_adjustment=4,
            confidence=RecommendationConfidence.HIGH,
            ranking_score=78,
            recommendation_class=RecommendationClass.STRONG_CANDIDATE,
            detected_condition=PropertyCondition.MODERN,
            positives=("Parking confirmed",),
            cautions=("Condition unknown",),
        ),
        market_context=None,
        confirmed_cluster_size=2,
        possible_duplicate_ids=(),
        last_seen=datetime.now(UTC),
    )

    text = format_buyer_ranking([candidate])

    assert "DB 7 | otodom:123" in text
    assert "STRONG_CANDIDATE" in text
    assert "Parking confirmed" in text
    assert "Condition unknown" in text
    assert "confirmed cluster representative (2 sources)" in text
    assert "Location audit: normalized=unknown | class=UNKNOWN" in text

    candidate.confirmed_cluster_size = 1
    review_text = format_buyer_ranking([candidate], possible_context={7: (8, 9)})
    assert "POSSIBLE overlap with DB 8, 9 (not confirmed)" in review_text
    assert "no confirmed cross-source duplicate" not in review_text


def test_report_handles_no_useful_candidates():
    assert "No current buyer-ranking candidates" in format_buyer_ranking([])
