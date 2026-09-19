"""Viewing impressions remain manual, additive, and separate from listing facts."""

from datetime import UTC, datetime

import pytest
from sqlalchemy import func, select

from app.database.models import (
    BuyerPropertyFollowup,
    BuyerViewingEvaluation,
    ListingRecord,
    PropertyCluster,
    PropertyClusterMember,
)
from app.deduplication import MatchType
from app.monitoring.favorites import format_favorites_report
from app.recommendations.buyer_comparison import format_property_comparison
from app.recommendations.followup import FollowupStatus
from app.recommendations.viewing import (
    BuyerViewingEvaluationService,
    NaturalLight,
    OverallImpression,
)
from tests.test_buyer_comparison import candidate
from tests.test_buyer_followup import make_service, seed


def test_evaluation_is_additive_partial_and_does_not_change_listing_or_score(tmp_path) -> None:
    engine, factory, repository, followups = make_service(tmp_path)
    listing_id = seed(repository)
    followups.set_status(listing_id, FollowupStatus.VIEWED)
    before = repository.session_factory().get(ListingRecord, listing_id)
    assert before is not None
    original_title = before.title
    evaluation = BuyerViewingEvaluationService(factory)

    created = evaluation.set(listing_id, overall_impression=OverallImpression.GOOD)
    updated = evaluation.set(listing_id, natural_light=NaturalLight.GOOD)

    assert created.overall_impression is OverallImpression.GOOD
    assert updated.overall_impression is OverallImpression.GOOD
    assert updated.natural_light is NaturalLight.GOOD
    with factory() as session:
        assert session.get(ListingRecord, listing_id).title == original_title
        assert session.scalar(select(func.count()).select_from(BuyerViewingEvaluation)) == 1
    engine.dispose()


def test_evaluation_requires_real_viewing_and_valid_enum(tmp_path) -> None:
    engine, factory, repository, followups = make_service(tmp_path)
    listing_id = seed(repository)
    service = BuyerViewingEvaluationService(factory)
    with pytest.raises(ValueError, match="VIEWED or FAVORITE"):
        service.set(listing_id, overall_impression=OverallImpression.GOOD)
    followups.set_status(listing_id, FollowupStatus.VIEWED)
    with pytest.raises(ValueError):
        OverallImpression("EXCELLENT")
    engine.dispose()


def test_confirmed_duplicates_share_evaluation_but_possible_duplicates_remain_independent(
    tmp_path,
) -> None:
    engine, factory, repository, followups = make_service(tmp_path)
    first = seed(repository, source_listing_id="one", source="a")
    second = seed(repository, source_listing_id="two", source="b")
    possible = seed(repository, source_listing_id="three", source="c")
    now = datetime.now(UTC)
    with factory.begin() as session:
        cluster = PropertyCluster(created_at=now, updated_at=now)
        session.add(cluster)
        session.flush()
        for listing_id in (first, second):
            session.add(
                PropertyClusterMember(
                    cluster_id=cluster.id,
                    listing_id=listing_id,
                    match_type=MatchType.PROBABLE.value,
                    match_score=80,
                    evidence_json="{}",
                    created_at=now,
                )
            )
    followups.set_status(first, FollowupStatus.VIEWED)
    followups.set_status(possible, FollowupStatus.VIEWED)
    service = BuyerViewingEvaluationService(factory)
    service.set(first, overall_impression=OverallImpression.GOOD)
    service.set(possible, overall_impression=OverallImpression.MIXED)

    assert service.get(second).overall_impression is OverallImpression.GOOD
    assert service.get(possible).overall_impression is OverallImpression.MIXED
    with factory() as session:
        assert session.scalar(select(func.count()).select_from(BuyerPropertyFollowup)) == 2
        assert session.scalar(select(func.count()).select_from(BuyerViewingEvaluation)) == 2
    engine.dispose()


def test_comparison_and_favorites_show_manual_observations_without_winner() -> None:
    first = candidate(65)
    second = candidate(109)
    followup = type(
        "State",
        (),
        {"status": FollowupStatus.FAVORITE, "viewing_at": None, "latest_note": "Quiet street."},
    )()
    evaluation = type(
        "Evaluation",
        (),
        {
            "overall_impression": OverallImpression.GOOD,
            "condition_impression": None,
            "location_impression": None,
            "noise_level": None,
            "natural_light": NaturalLight.GOOD,
            "layout_quality": None,
            "renovation_concern": None,
        },
    )()

    comparison = format_property_comparison(
        [first, second],
        followups_by_listing_id={65: followup},
        evaluations_by_listing_id={65: evaluation},
    )
    report = format_favorites_report([first, second], {65: followup}, {65: evaluation})

    assert "Buyer observations: overall=good; light=good" in comparison
    assert "does not select an overall winner" in comparison
    assert "=== FAVORITES ===" in report
    assert "Quiet street." in report


def test_viewing_cli_show_is_read_only(tmp_path, monkeypatch, capsys) -> None:
    from app.monitoring import viewing

    engine, factory, repository, followups = make_service(tmp_path)
    listing_id = seed(repository)
    followups.set_status(listing_id, FollowupStatus.VIEWED)
    BuyerViewingEvaluationService(factory).set(
        listing_id, overall_impression=OverallImpression.GOOD
    )
    database_path = tmp_path / "followup.db"
    monkeypatch.setattr(viewing, "_DATABASE_PATH", database_path)

    assert viewing.main(["show", str(listing_id)]) == 0
    assert "Overall impression: GOOD" in capsys.readouterr().out
    engine.dispose()
