"""Isolated database and mocked Telegram coverage for independent buyer decisions."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete, event, func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.database import ListingRepository, create_database_engine, initialize_database
from app.database.models import (
    BuyerDecisionRecord,
    BuyerPropertyFollowup,
    BuyerPropertyNote,
    BuyerViewingEvaluation,
    ListingRecord,
    PropertyCluster,
    PropertyClusterMember,
    SharedBuyerMigration,
)
from app.monitoring.buyer_decisions import main as decisions_main
from app.monitoring.followup import main as followup_main
from app.recommendations.decisions import (
    BuyerDecision,
    BuyerDecisionService,
    DecisionFilter,
    format_decisions,
    migrate_legacy_decisions,
)
from app.recommendations.followup import BuyerFollowupService, FollowupStatus
from app.recommendations.viewing import BuyerViewingEvaluationService, OverallImpression
from app.telegram.client import TelegramClient
from app.telegram.control import TelegramControlService
from app.telegram.controls import build_followup_keyboard, followup_reply_markup
from app.telegram.settings import BuyerSettings, TelegramConfigurationError, TelegramSettings
from tests.test_telegram_controls import FakeControlApi, callback, seed

A, B, C = 101, 202, 303
NOW = datetime(2026, 10, 4, 12, tzinfo=UTC)


@pytest.fixture(autouse=True)
def no_real_telegram(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Shared buyer tests must never call the real Telegram API.")

    monkeypatch.setattr(TelegramClient, "_post", forbidden)


@pytest.fixture
def database(tmp_path):
    path = tmp_path / "shared-buyer.db"
    engine = create_database_engine(f"sqlite:///{path.as_posix()}")
    initialize_database(engine)
    factory = sessionmaker(engine, expire_on_commit=False)
    repository = ListingRepository(factory)
    ids = [seed(repository, source_listing_id=str(i)) for i in range(6)]
    yield path, engine, factory, repository, ids
    engine.dispose()


def services(database, buyers=(A, B)):
    _, _, factory, _, _ = database
    migrate_legacy_decisions(factory)
    api = FakeControlApi()
    controls = TelegramControlService(
        BuyerFollowupService(factory),
        api,
        allowed_user_ids=buyers,
        buyer_labels={A: "Buyer A", B: "Buyer B"},
    )
    return BuyerDecisionService(factory, buyers), BuyerFollowupService(factory), api, controls


@pytest.mark.parametrize("first_rejects", [True, False])
def test_cross_user_callbacks_preserve_both_choices_and_do_not_reject_globally(
    database, first_rejects
):
    decisions, followups, api, controls = services(database)
    listing_id = database[4][0]
    controls.process_update(callback(1, listing_id, "FAVORITE", user_id=A))
    controls.process_update(callback(2, listing_id, "FAVORITE", user_id=B))
    assert decisions.get(listing_id).all_interested
    assert "Both interested" in str(api.refreshes[-1])
    rejecting = A if first_rejects else B
    interested = B if first_rejects else A
    controls.process_update(callback(3, listing_id, "REJECTED", user_id=rejecting))
    snapshot = decisions.get(listing_id)
    assert snapshot.decision_for(rejecting) is BuyerDecision.REJECTED
    assert snapshot.decision_for(interested) is BuyerDecision.INTERESTED
    assert snapshot.conflicting and not snapshot.all_interested
    assert followups.get(listing_id).status is FollowupStatus.NEW
    assert decisions.query(DecisionFilter.INTERESTED, user_id=interested)[0] == snapshot
    assert "Different decisions" in str(api.refreshes[-1])
    assert "fu:1:FAVORITE" in str(api.refreshes[-1])
    controls.process_update(callback(4, listing_id, "FAVORITE", user_id=rejecting))
    assert decisions.get(listing_id).all_interested  # Choices can be revised independently.


def test_one_interested_other_undecided_and_need_info_is_personal(database):
    decisions, followups, _, controls = services(database)
    listing_id = database[4][0]
    controls.process_update(callback(1, listing_id, "FAVORITE", user_id=A))
    snapshot = decisions.get(listing_id)
    assert snapshot.decision_for(B) is None and not snapshot.all_interested
    assert "Buyer 2: No decision yet" in format_decisions(snapshot)
    controls.process_update(callback(2, listing_id, "NEEDS_INFO", user_id=B))
    snapshot = decisions.get(listing_id)
    assert snapshot.decision_for(A) is BuyerDecision.INTERESTED
    assert snapshot.decision_for(B) is BuyerDecision.NEEDS_INFO
    assert followups.get(listing_id).status is FollowupStatus.NEW


def test_repeated_personal_callback_keeps_one_row_and_timestamps(database):
    decisions, _, _, controls = services(database)
    listing_id = database[4][0]
    decisions.set_decision(listing_id, A, BuyerDecision.INTERESTED, now=NOW)
    controls.process_update(callback(1, listing_id, "FAVORITE", user_id=A))
    controls.process_update(callback(2, listing_id, "FAVORITE", user_id=A))
    with database[2]() as session:
        records = session.scalars(select(BuyerDecisionRecord)).all()
        assert len(records) == 1
        assert records[0].created_at == records[0].updated_at == NOW.replace(tzinfo=None)


def test_individual_shared_gap_and_conflict_queries(database):
    decisions, _, _, _ = services(database)
    both, only_a, only_b, conflict, info, untouched = database[4]
    for listing_id in (both, only_a, conflict):
        decisions.set_decision(listing_id, A, BuyerDecision.INTERESTED)
    for listing_id in (both, only_b):
        decisions.set_decision(listing_id, B, BuyerDecision.INTERESTED)
    decisions.set_decision(conflict, B, BuyerDecision.REJECTED)
    decisions.set_decision(info, A, BuyerDecision.NEEDS_INFO)

    def ids(filter_, user=None):
        return [s.listing_id for s in decisions.query(filter_, user_id=user)]

    assert ids(DecisionFilter.INTERESTED, A) == [both, only_a, conflict]
    assert ids(DecisionFilter.INTERESTED, B) == [both, only_b]
    assert ids(DecisionFilter.REJECTED, B) == [conflict]
    assert ids(DecisionFilter.UNDECIDED, A) == [only_b, untouched]
    assert ids(DecisionFilter.SHARED) == [both]
    assert ids(DecisionFilter.WAITING, A) == [only_a]
    assert ids(DecisionFilter.TO_DECIDE, A) == [only_b]
    assert ids(DecisionFilter.CONFLICT) == [conflict]


@pytest.mark.parametrize("buyers", [(A,), (A, B), (A, B, C)])
def test_consensus_is_all_configured_active_buyers_and_inactive_history_is_retained(
    database, buyers
):
    decisions, _, _, _ = services(database, buyers)
    listing_id = database[4][0]
    for buyer in buyers[:-1]:
        assert not decisions.set_decision(
            listing_id, buyer, BuyerDecision.INTERESTED
        ).all_interested
    assert decisions.set_decision(listing_id, buyers[-1], BuyerDecision.INTERESTED).all_interested
    # Removing a buyer changes the derived intersection, never deletes their history.
    assert BuyerDecisionService(database[2], [A]).get(listing_id).all_interested
    if B in buyers:
        BuyerDecisionService(database[2], [A, B]).set_decision(
            listing_id, B, BuyerDecision.REJECTED
        )
        assert BuyerDecisionService(database[2], [A]).get(listing_id).all_interested
        assert not BuyerDecisionService(database[2], [A, B]).get(listing_id).all_interested


def test_second_buyer_can_contact_book_and_view_without_changing_decisions(database):
    decisions, followups, api, controls = services(database)
    listing_id = database[4][0]
    decisions.set_decision(listing_id, A, BuyerDecision.REJECTED)
    decisions.set_decision(listing_id, B, BuyerDecision.INTERESTED)
    before = decisions.get(listing_id)
    controls.process_update(callback(1, listing_id, "CONTACTED", user_id=B))
    assert followups.get(listing_id).status is FollowupStatus.CONTACTED
    controls.process_update(command(B, f"/viewing {listing_id} 2026-10-10 17:00"))
    booked = followups.get(listing_id)
    assert booked.status is FollowupStatus.VIEWING_BOOKED and booked.viewing_at is not None
    controls.process_update(command(A, f"/viewed {listing_id}"))
    viewed = followups.get(listing_id)
    assert viewed.status is FollowupStatus.VIEWED
    assert viewed.contacted_at and viewed.viewing_at and viewed.viewed_at
    assert decisions.get(listing_id) == before
    controls.process_update(command(B, f"/decisions {listing_id}"))
    assert "VIEWED" in api.replies[-1][1]


def command(buyer, text):
    return {"message": {"from": {"id": buyer}, "chat": {"id": 55}, "text": text}}


def test_unauthorized_and_malformed_user_cannot_mutate_or_read(database):
    decisions, followups, api, controls = services(database)
    listing_id = database[4][0]
    for buyer in (999, None, True, str(A)):
        for action in (
            "FAVORITE", "REJECTED", "NEEDS_INFO", "CONTACTED", "VIEWING", "VIEWED", "STATUS",
        ):
            controls.process_update(callback(1, listing_id, action, user_id=buyer))
        controls.process_update(command(buyer, f"/viewed {listing_id}"))
        controls.process_update(command(buyer, "/shared"))
    assert decisions.get(listing_id).decision_for(A) is None
    assert followups.get(listing_id).id is None
    assert all(text == "Not authorized." for _, text in api.answers)
    assert not api.replies and not api.refreshes
    with pytest.raises(ValueError, match="not active"):
        decisions.set_decision(listing_id, 999, BuyerDecision.INTERESTED)


@pytest.mark.parametrize("status", [
    FollowupStatus.NEW, FollowupStatus.CONTACTED,
    FollowupStatus.VIEWING_BOOKED, FollowupStatus.VIEWED,
])
def test_partner_keyboard_keeps_personal_actions_and_valid_shared_actions(database, status):
    decisions, _, _, _ = services(database)
    listing_id = database[4][0]
    decisions.set_decision(listing_id, A, BuyerDecision.INTERESTED)
    snapshot = decisions.set_decision(listing_id, B, BuyerDecision.NEEDS_INFO)
    keyboard = build_followup_keyboard(
        listing_id, status, decisions=snapshot, labels={A: "Samet", B: "Partner"},
    )
    rows = [[button["text"] for button in row] for row in keyboard["inline_keyboard"]
            if any(not button["callback_data"].endswith(":STATUS") for button in row)]
    assert rows[-1] == ["⭐ Interested", "🚫 Reject"]
    assert rows[0][0] == "❓ Need info"
    if status is FollowupStatus.NEW:
        assert rows == [
            ["❓ Need info", "☎️ Contacted"],
            ["📅 Book viewing", "👀 Viewed"],
            ["⭐ Interested", "🚫 Reject"],
        ]
    if status in {FollowupStatus.NEW, FollowupStatus.CONTACTED, FollowupStatus.VIEWING_BOOKED}:
        assert any("👀 Viewed" in row for row in rows)
    else:
        assert rows == [["❓ Need info"], ["⭐ Interested", "🚫 Reject"]]
    assert "Samet: Interested" in str(keyboard)
    assert "Partner: Need info" in str(keyboard)
    assert all(len(button["callback_data"].encode("utf-8")) <= 64
               for row in keyboard["inline_keyboard"] for button in row)


@pytest.mark.parametrize("actor", [A, B])
@pytest.mark.parametrize("contacted", [False, True])
def test_either_buyer_can_mark_viewed_directly_and_repeat_without_changing_choices(
    database, actor, contacted,
):
    decisions, followups, _, controls = services(database)
    listing_id = database[4][0]
    decisions.set_decision(listing_id, A, BuyerDecision.INTERESTED)
    decisions.set_decision(listing_id, B, BuyerDecision.REJECTED)
    personal_before = decisions.get(listing_id)
    if contacted:
        controls.process_update(callback(1, listing_id, "CONTACTED", user_id=actor))
    controls.process_update(callback(2, listing_id, "VIEWED", user_id=actor))
    first = followups.get(listing_id)
    assert first.status is FollowupStatus.VIEWED
    controls.process_update(callback(3, listing_id, "VIEWED", user_id=actor))
    assert followups.get(listing_id) == first
    assert decisions.get(listing_id) == personal_before


def test_all_partner_actions_and_notes_preserve_listing_scoring_and_enrichment(database):
    decisions, followups, _, controls = services(database)
    factory, listing_id = database[2], database[4][0]
    with factory.begin() as session:
        record = session.get(ListingRecord, listing_id)
        record.has_parking = True
        record.construction_year = 2024
        record.condition = "modern"
        record.opportunity_score = 77
        record.opportunity_tier = "WORTH_REVIEWING"
        record.is_shortlisted = True
        record.scoring_reasons = '["verified parking"]'
        record.scoring_cautions = '[]'
        record.opportunity_scored_at = NOW
    preserved_tables = (
        "listings", "listing_identity_aliases", "manual_listing_enrichments",
        "price_history", "notification_outbox", "recommendations",
        "property_clusters", "property_cluster_members", "shared_buyer_migration",
    )

    def preserved_state():
        with factory() as session:
            return {table: session.execute(text(f"SELECT * FROM {table} ORDER BY id")).all()
                    for table in preserved_tables}

    before = preserved_state()
    controls.process_update(callback(1, listing_id, "FAVORITE", user_id=A))
    controls.process_update(callback(2, listing_id, "REJECTED", user_id=B))
    controls.process_update(callback(3, listing_id, "NEEDS_INFO", user_id=B))
    controls.process_update(callback(4, listing_id, "CONTACTED", user_id=B))
    contacted = followups.get(listing_id)
    controls.process_update(callback(5, listing_id, "CONTACTED", user_id=A))
    assert followups.get(listing_id) == contacted
    controls.process_update(callback(6, listing_id, "VIEWING", user_id=A))
    assert followups.get(listing_id) == contacted
    controls.process_update(command(B, f"/viewing {listing_id} 2026-10-20 17:00"))
    booked = followups.get(listing_id)
    controls.process_update(command(A, f"/viewing {listing_id} 2026-10-20 17:00"))
    assert followups.get(listing_id) == booked
    controls.process_update(callback(7, listing_id, "VIEWED", user_id=A))
    viewed = followups.get(listing_id)
    controls.process_update(command(B, f"/viewed {listing_id}"))
    assert followups.get(listing_id) == viewed
    followups.add_note(listing_id, "Shared parking question")
    assert followups.get(listing_id).notes == ("Shared parking question",)
    assert decisions.get(listing_id).decision_for(A) is BuyerDecision.INTERESTED
    assert decisions.get(listing_id).decision_for(B) is BuyerDecision.NEEDS_INFO
    assert preserved_state() == before
    with factory() as session:
        assert session.execute(text("PRAGMA foreign_key_check")).all() == []


def test_shortlist_commands_present_current_users_list_and_shared_state(database):
    decisions, _, api, controls = services(database)
    both, only_a = database[4][:2]
    for listing_id in (both, only_a):
        decisions.set_decision(listing_id, A, BuyerDecision.INTERESTED)
    decisions.set_decision(both, B, BuyerDecision.INTERESTED)
    controls.process_update(command(B, "/shortlist"))
    assert f"DB {both}" in api.replies[-1][1] and f"DB {only_a}" not in api.replies[-1][1]
    controls.process_update(command(A, "/shared@ExampleBot"))
    assert "Both interested" in api.replies[-1][1] and f"DB {only_a}" not in api.replies[-1][1]
    controls.process_update(command(B, f"/decisions {only_a}"))
    assert "Buyer A: Interested" in api.replies[-1][1]
    assert "Buyer B: No decision yet" in api.replies[-1][1]
    assert str(A) not in api.replies[-1][1] and str(B) not in api.replies[-1][1]


def test_configuration_supports_legacy_multi_primary_and_labels():
    base = {"TELEGRAM_BOT_TOKEN": "test-token", "TELEGRAM_CHAT_ID": "test-chat"}
    old = TelegramSettings.from_environment(environment=base | {"TELEGRAM_ALLOWED_USER_ID": str(A)})
    assert old.require_allowed_user_id() == A and old.require_allowed_user_ids() == (A,)
    assert old.primary_buyer_id == A
    multi = TelegramSettings.from_environment(
        environment=base
        | {
            "TELEGRAM_ALLOWED_USER_IDS": f"{B}, {A}, {A}",
            "TELEGRAM_PRIMARY_BUYER_ID": str(B),
            "TELEGRAM_BUYER_LABELS": f'{{"{A}": "Buyer A", "{B}": "Buyer B"}}',
        }
    )
    assert multi.require_allowed_user_ids() == (A, B) and multi.primary_buyer_id == B
    assert dict(multi.buyer_labels)[A] == "Buyer A"
    assert (
        BuyerSettings.from_environment(
            environment={
                "TELEGRAM_ALLOWED_USER_IDS": f"{A},{B}",
            }
        ).primary_buyer_id
        is None
    )


@pytest.mark.parametrize(
    "config",
    [
        {"TELEGRAM_ALLOWED_USER_IDS": "abc"},
        {"TELEGRAM_ALLOWED_USER_IDS": "1,"},
        {"TELEGRAM_ALLOWED_USER_IDS": "0,2"},
        {"TELEGRAM_ALLOWED_USER_ID": "-1"},
        {"TELEGRAM_ALLOWED_USER_IDS": str(2**63)},
        {"TELEGRAM_ALLOWED_USER_IDS": "101,202", "TELEGRAM_ALLOWED_USER_ID": "303"},
        {"TELEGRAM_ALLOWED_USER_IDS": "101,202", "TELEGRAM_PRIMARY_BUYER_ID": "303"},
        {"TELEGRAM_ALLOWED_USER_IDS": "101,202", "TELEGRAM_BUYER_LABELS": "[]"},
        {"TELEGRAM_ALLOWED_USER_IDS": "101,202", "TELEGRAM_BUYER_LABELS": '{"303":"Buyer"}'},
        {"TELEGRAM_ALLOWED_USER_IDS": "101,202", "TELEGRAM_BUYER_LABELS": '{"101":""}'},
        {"TELEGRAM_ALLOWED_USER_IDS": "101,202", "TELEGRAM_BUYER_LABELS": '{"101":"A\\nB"}'},
    ],
)
def test_invalid_configuration_fails_without_revealing_values(config):
    with pytest.raises(TelegramConfigurationError):
        BuyerSettings.from_environment(environment=config)


def test_missing_allowed_users_fails_closed(database):
    with pytest.raises(TelegramConfigurationError):
        BuyerSettings.from_environment(environment={}).require_allowed_user_ids()
    with pytest.raises(ValueError, match="active buyer"):
        BuyerDecisionService(database[2], [])


def test_legacy_migration_preserves_personal_and_operational_data_and_is_rerunnable(database):
    _, _, factory, _, ids = database
    followups = BuyerFollowupService(factory)
    for listing_id, status in zip(
        ids,
        (
            FollowupStatus.FAVORITE,
            FollowupStatus.REJECTED,
            FollowupStatus.NEEDS_INFO,
            FollowupStatus.CONTACTED,
            FollowupStatus.VIEWING_BOOKED,
            FollowupStatus.VIEWED,
        ),
        strict=True,
    ):
        if status is FollowupStatus.VIEWING_BOOKED:
            followups.book_viewing(listing_id, NOW + timedelta(days=1), now=NOW)
        else:
            followups.set_status(listing_id, status, now=NOW)
    followups.add_note(ids[0], "Exact legacy buyer note", now=NOW)
    original_booked = followups.get(ids[4])
    with pytest.raises(ValueError, match="PRIMARY_BUYER"):
        migrate_legacy_decisions(factory)
    assert followups.get(ids[1]).status is FollowupStatus.REJECTED
    with factory() as session:
        assert session.scalar(select(func.count()).select_from(BuyerDecisionRecord)) == 0
        assert session.get(SharedBuyerMigration, 1) is None
    assert migrate_legacy_decisions(factory, A) == 3
    decisions = BuyerDecisionService(factory, [A, B])
    assert decisions.get(ids[0]).decision_for(A) is BuyerDecision.INTERESTED
    assert decisions.get(ids[1]).decision_for(A) is BuyerDecision.REJECTED
    assert decisions.get(ids[2]).decision_for(A) is BuyerDecision.NEEDS_INFO
    assert all(decisions.get(i).decision_for(B) is None for i in ids)
    assert all(followups.get(i).status is FollowupStatus.NEW for i in ids[:3])
    assert followups.get(ids[0]).latest_note == "Exact legacy buyer note"
    assert followups.get(ids[3]).status is FollowupStatus.CONTACTED
    assert followups.get(ids[4]) == original_booked
    assert followups.get(ids[5]).status is FollowupStatus.VIEWED
    assert migrate_legacy_decisions(factory, A) == 0
    decisions.set_decision(ids[0], A, BuyerDecision.REJECTED)
    assert migrate_legacy_decisions(factory, A) == 0
    assert decisions.get(ids[0]).decision_for(A) is BuyerDecision.REJECTED
    with factory() as session:
        assert session.scalar(select(func.count()).select_from(BuyerDecisionRecord)) == 3
    with pytest.raises(ValueError, match="different primary"):
        migrate_legacy_decisions(factory, B)
    for status in (FollowupStatus.REJECTED, FollowupStatus.FAVORITE, FollowupStatus.NEEDS_INFO):
        with pytest.raises(ValueError, match="buyer identity"):
            followups.set_status(ids[0], status, force=True)


def test_migration_restores_previous_shared_workflow_and_historical_personal_choice(database):
    factory, ids = database[2], database[4]
    followups = BuyerFollowupService(factory)
    followups.set_status(ids[0], FollowupStatus.CONTACTED, now=NOW)
    followups.set_status(ids[0], FollowupStatus.REJECTED, now=NOW + timedelta(hours=1))
    followups.book_viewing(ids[1], NOW + timedelta(days=1), now=NOW)
    followups.set_status(ids[1], FollowupStatus.FAVORITE, now=NOW + timedelta(hours=1))
    followups.set_status(ids[2], FollowupStatus.VIEWED, now=NOW)
    followups.set_status(ids[2], FollowupStatus.NEEDS_INFO, force=True)
    followups.set_status(ids[3], FollowupStatus.FAVORITE, now=NOW)
    followups.set_status(ids[3], FollowupStatus.VIEWED, now=NOW + timedelta(hours=1))
    assert migrate_legacy_decisions(factory, A) == 4
    assert followups.get(ids[0]).status is FollowupStatus.CONTACTED
    assert followups.get(ids[1]).status is FollowupStatus.VIEWING_BOOKED
    assert followups.get(ids[2]).status is FollowupStatus.VIEWED
    decisions = BuyerDecisionService(factory, [A, B])
    assert decisions.get(ids[3]).decision_for(A) is BuyerDecision.INTERESTED


@pytest.mark.parametrize("gap", [timedelta(0), timedelta(hours=1)])
def test_ambiguous_first_occurrence_history_stops_migration_atomically(database, gap):
    factory, ids = database[2], database[4]
    followups = BuyerFollowupService(factory)
    followups.set_status(ids[0], FollowupStatus.FAVORITE, now=NOW)
    followups.set_status(ids[1], FollowupStatus.FAVORITE, now=NOW)
    followups.set_status(ids[1], FollowupStatus.REJECTED, now=NOW + gap)
    followups.set_status(ids[1], FollowupStatus.VIEWED, force=True)
    with pytest.raises(ValueError, match="Ambiguous legacy"):
        migrate_legacy_decisions(factory, A)
    with factory() as session:
        assert session.scalar(select(func.count()).select_from(BuyerDecisionRecord)) == 0
        assert session.get(SharedBuyerMigration, 1) is None
    assert followups.get(ids[0]).status is FollowupStatus.FAVORITE


def test_migration_preserves_historical_viewing_evaluation_without_viewed_timestamp(database):
    factory, listing_id = database[2], database[4][0]
    followups = BuyerFollowupService(factory)
    legacy = followups.set_status(listing_id, FollowupStatus.FAVORITE, now=NOW)
    with factory.begin() as session:
        session.add(
            BuyerViewingEvaluation(
                followup_id=legacy.id,
                overall_impression="GOOD",
                created_at=NOW,
                updated_at=NOW,
            )
        )
    assert migrate_legacy_decisions(factory, A) == 1
    assert followups.get(listing_id).status is FollowupStatus.VIEWED
    with factory() as session:
        evaluation = session.scalar(select(BuyerViewingEvaluation))
        assert evaluation.followup_id == legacy.id and evaluation.overall_impression == "GOOD"
    assert (
        BuyerViewingEvaluationService(factory).get(listing_id).overall_impression
        is OverallImpression.GOOD
    )


def test_migration_rolls_back_when_an_unreceipted_existing_choice_would_be_overwritten(database):
    factory, ids = database[2], database[4]
    followups = BuyerFollowupService(factory)
    first = followups.set_status(ids[0], FollowupStatus.FAVORITE, now=NOW)
    second = followups.set_status(ids[1], FollowupStatus.FAVORITE, now=NOW)
    with factory.begin() as session:
        session.add(
            BuyerDecisionRecord(
                followup_id=second.id,
                telegram_user_id=A,
                decision="REJECTED",
                created_at=NOW,
                updated_at=NOW,
            )
        )
    with pytest.raises(ValueError, match="without migration receipt"):
        migrate_legacy_decisions(factory, A)
    assert followups.get(ids[0]).status is FollowupStatus.FAVORITE
    with factory() as session:
        assert session.scalar(select(func.count()).select_from(BuyerDecisionRecord)) == 1
        assert session.get(SharedBuyerMigration, 1) is None
        assert session.scalar(select(BuyerDecisionRecord.followup_id)) != first.id


def test_explicit_migration_is_required_and_additive_schema_upgrade_keeps_old_rows(database):
    _, engine, factory, _, ids = database
    BuyerFollowupService(factory).set_status(ids[0], FollowupStatus.FAVORITE)
    # Simulate an actual pre-upgrade DB with no new tables.
    BuyerDecisionRecord.__table__.drop(engine)
    SharedBuyerMigration.__table__.drop(engine)
    initialize_database(engine)
    initialize_database(engine)
    decisions = BuyerDecisionService(factory, [A, B])
    with pytest.raises(ValueError, match="explicit"):
        decisions.set_decision(ids[0], B, BuyerDecision.INTERESTED)
    assert migrate_legacy_decisions(factory, A) == 1
    assert decisions.get(ids[0]).decision_for(A) is BuyerDecision.INTERESTED


def test_fk_constraints_uniqueness_and_cascade_deletion(database):
    decisions, followups, _, _ = services(database)
    listing_id = database[4][0]
    decisions.set_decision(listing_id, A, BuyerDecision.INTERESTED)
    followup_id = followups.get(listing_id).id
    for values in (
        {"followup_id": followup_id, "telegram_user_id": A, "decision": "INTERESTED"},
        {"followup_id": 9999, "telegram_user_id": B, "decision": "INTERESTED"},
        {"followup_id": followup_id, "telegram_user_id": B, "decision": "INVALID"},
        {"followup_id": followup_id, "telegram_user_id": 0, "decision": "INTERESTED"},
    ):
        with pytest.raises(IntegrityError), database[2].begin() as session:
            session.add(BuyerDecisionRecord(**values, created_at=NOW, updated_at=NOW))
    with database[2].begin() as session:
        session.execute(
            delete(BuyerPropertyFollowup).where(BuyerPropertyFollowup.id == followup_id)
        )
    with database[2]() as session:
        assert session.scalar(select(func.count()).select_from(BuyerDecisionRecord)) == 0
        assert session.execute(text("PRAGMA foreign_key_check")).all() == []


def test_batch_rendering_and_query_reads_do_not_write_or_scale_queries_per_listing(database):
    decisions, _, _, _ = services(database)
    for listing_id in database[4]:
        decisions.set_decision(listing_id, A, BuyerDecision.INTERESTED)
    sql = []
    event.listen(database[1], "before_cursor_execute", lambda *args: sql.append(args[2]))
    before = database[0].read_bytes()
    decisions.get_many([database[4][0]])
    small_count = len(sql)
    sql.clear()
    decisions.get_many(database[4])
    assert len(sql) == small_count
    assert before == database[0].read_bytes()


def test_confirmed_cluster_shares_personal_identity_without_merging_users(database):
    decisions, _, _, controls = services(database)
    first, second, third = database[4][:3]
    with database[2].begin() as session:
        cluster = PropertyCluster(created_at=NOW, updated_at=NOW)
        session.add(cluster)
        session.flush()
        for listing_id in (first, second):
            session.add(
                PropertyClusterMember(
                    cluster_id=cluster.id,
                    listing_id=listing_id,
                    match_type="EXACT",
                    match_score=100,
                    evidence_json="[]",
                    created_at=NOW,
                )
            )
    controls.process_update(callback(1, first, "FAVORITE", user_id=A))
    controls.process_update(callback(2, second, "REJECTED", user_id=B))
    assert decisions.get(first) == decisions.get(second)
    assert decisions.get(second).conflicting
    assert decisions.get(third).decision_for(A) is None
    assert len(decisions.query(DecisionFilter.INTERESTED, user_id=A)) == 1


def test_later_cluster_join_cannot_silently_select_one_of_two_buyer_histories(database):
    decisions, _, _, _ = services(database)
    first, second = database[4][:2]
    decisions.set_decision(first, A, BuyerDecision.INTERESTED)
    decisions.set_decision(second, A, BuyerDecision.REJECTED)
    with database[2].begin() as session:
        cluster = PropertyCluster(created_at=NOW, updated_at=NOW)
        session.add(cluster)
        session.flush()
        for listing_id in (first, second):
            session.add(
                PropertyClusterMember(
                    cluster_id=cluster.id,
                    listing_id=listing_id,
                    match_type="EXACT",
                    match_score=100,
                    evidence_json="[]",
                    created_at=NOW,
                )
            )
    with pytest.raises(ValueError, match="Multiple follow-ups"):
        decisions.get(first)
    with pytest.raises(ValueError, match="Multiple follow-ups"):
        decisions.set_decision(second, B, BuyerDecision.INTERESTED)
    with database[2]() as session:
        assert sorted(session.scalars(select(BuyerDecisionRecord.decision)).all()) == [
            "INTERESTED",
            "REJECTED",
        ]


def test_listing_deletion_cascades_through_workflow_to_personal_choices(database):
    decisions, followups, _, _ = services(database)
    listing_id = database[4][0]
    decisions.set_decision(listing_id, A, BuyerDecision.INTERESTED)
    followups.add_note(listing_id, "Shared note")
    with database[2].begin() as session:
        session.execute(delete(ListingRecord).where(ListingRecord.id == listing_id))
    with database[2]() as session:
        assert session.scalar(select(func.count()).select_from(BuyerPropertyFollowup)) == 0
        assert session.scalar(select(func.count()).select_from(BuyerDecisionRecord)) == 0
        assert session.scalar(select(func.count()).select_from(BuyerPropertyNote)) == 0
        assert session.execute(text("PRAGMA foreign_key_check")).all() == []


def test_cli_migration_personal_selection_and_reports_use_only_isolated_database(
    database,
    monkeypatch,
    capsys,
):
    path, _, factory, _, ids = database
    monkeypatch.setenv("TELEGRAM_ALLOWED_USER_IDS", f"{A},{B}")
    monkeypatch.setenv("TELEGRAM_PRIMARY_BUYER_ID", str(A))
    monkeypatch.setenv("TELEGRAM_BUYER_LABELS", f'{{"{A}":"Buyer A","{B}":"Buyer B"}}')
    prefix = ["--database", str(path)]
    assert decisions_main(prefix + ["migrate"]) == 0
    assert decisions_main(prefix + ["set", str(ids[0]), "INTERESTED", "--user-id", str(A)]) == 0
    assert decisions_main(prefix + ["list", "--filter", "shared"]) == 0
    assert "No properties match" in capsys.readouterr().out
    assert decisions_main(prefix + ["set", str(ids[0]), "INTERESTED", "--user-id", str(B)]) == 0
    before = path.read_bytes()
    assert decisions_main(prefix + ["list", "--filter", "shared"]) == 0
    assert "Both interested" in capsys.readouterr().out
    assert path.read_bytes() == before
    monkeypatch.setattr("app.monitoring.followup._DATABASE_PATH", path)
    assert followup_main(["reject", str(ids[0]), "Buyer reason", "--user-id", str(A)]) == 0
    decisions = BuyerDecisionService(factory, [A, B])
    assert decisions.get(ids[0]).conflicting
    with factory() as session:
        assert session.scalar(select(BuyerPropertyNote.note)) == "Buyer reason"
    assert followup_main(["reject", str(ids[0]), "No implicit global veto"]) == 2
    assert decisions_main(prefix + ["migrate", "--primary-buyer-id", str(B)]) == 2


def test_delivered_keyboard_displays_decisions_without_writing_or_exposing_ids(
    database, monkeypatch
):
    decisions, _, _, _ = services(database)
    listing_id = database[4][0]
    decisions.set_decision(listing_id, A, BuyerDecision.INTERESTED)
    monkeypatch.setenv("TELEGRAM_ALLOWED_USER_IDS", f"{A},{B}")
    before = database[0].read_bytes()
    markup = str(followup_reply_markup(database[3], listing_id))
    assert "Buyer 1: Interested" in markup and "Buyer 2: No decision yet" in markup
    assert str(A) not in markup and str(B) not in markup
    assert before == database[0].read_bytes()
