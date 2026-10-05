"""Migration boundaries and seeded inventory in the combined feature schema."""

import socket
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path

import pytest
from sqlalchemy import func, select, text

from app.database import initialize_database
from app.database.models import (
    BuyerDecisionRecord,
    ListingRecord,
    NotificationOutboxRecord,
    PriceHistoryRecord,
    RecommendationRecord,
    SharedBuyerMigration,
)
from app.inventory import backfill_cli
from app.inventory.domiporta_html import DomiportaHtmlSnapshotParser
from app.recommendations.decisions import (
    BuyerDecision,
    BuyerDecisionService,
    migrate_legacy_decisions,
)
from app.recommendations.followup import BuyerFollowupService, FollowupStatus
from app.recommendations.service import RecommendationService
from app.telegram import control_runner
from app.telegram.client import TelegramClient
from app.telegram.control import TelegramControlService, TelegramControlWorker
from app.telegram.controls import followup_reply_markup
from app.telegram.settings import TelegramSettings
from tests.test_manual_inventory_backfill import OBSERVED_AT, _service
from tests.test_telegram_controls import FakeControlApi, callback

FIXTURE = Path(__file__).parent / "fixtures" / "domiporta_apartments_results.html"
BUYER = 123


@pytest.fixture(autouse=True)
def isolated_settings_and_network(monkeypatch):
    for key in (
        "TELEGRAM_ALLOWED_USER_ID", "TELEGRAM_ALLOWED_USER_IDS",
        "TELEGRAM_PRIMARY_BUYER_ID", "TELEGRAM_BUYER_LABELS",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr("app.telegram.settings.load_dotenv", lambda **kwargs: None)

    def forbidden(*args, **kwargs):
        pytest.fail("Integration validation must not use the network or deliver messages.")

    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(TelegramClient, "_post", forbidden)


@pytest.fixture
def inventory(tmp_path):
    engine, repository, service = _service(tmp_path)
    seed = DomiportaHtmlSnapshotParser().parse_html(
        FIXTURE.read_text(encoding="utf-8"), observed_at=OBSERVED_AT,
    ).seeds[0]
    yield tmp_path / "manual.db", engine, repository, service, seed
    engine.dispose()


@pytest.mark.parametrize("action", ["FAVORITE", "REJECTED", "NEEDS_INFO"])
def test_legacy_callbacks_and_delivery_keyboard_work_without_migration(
    inventory, monkeypatch, action,
):
    _, _, repository, service, seed = inventory
    service.import_seeds([seed])
    monkeypatch.setenv("TELEGRAM_ALLOWED_USER_ID", str(BUYER))
    followups = BuyerFollowupService(repository.session_factory)
    api = FakeControlApi()
    controls = TelegramControlService(followups, api, allowed_user_id=BUYER)
    controls.process_update(callback(1, 1, action))
    before = followups.get(1)
    controls.process_update(callback(2, 1, action))
    repeated = followups.get(1)
    # Legacy writes refresh updated_at, but retain identity and first-occurrence history.
    assert repeated == replace(before, updated_at=repeated.updated_at)
    assert before.status is FollowupStatus(action)
    assert api.answers[-1] == ("callback-2", f"Follow-up: {action}")
    controls.process_update(callback(3, 1, "CONTACTED", user_id=999))
    assert followups.get(1) == repeated
    markup = followup_reply_markup(repository, 1)
    assert f"Follow-up: {action.replace('_', ' ')}" in str(markup)
    if action == "REJECTED":
        assert "fu:1:FAVORITE" not in str(markup)  # Legacy reopening still requires force.
    with repository.session_factory() as session:
        assert session.get(SharedBuyerMigration, 1) is None
        assert session.scalar(select(func.count()).select_from(BuyerDecisionRecord)) == 0


@pytest.mark.parametrize(
    ("configuration", "migrated", "starts"),
    [
        ({"TELEGRAM_ALLOWED_USER_ID": "123"}, False, True),
        ({"TELEGRAM_ALLOWED_USER_ID": "123"}, True, True),
        ({"TELEGRAM_ALLOWED_USER_IDS": "123,456"}, False, False),
        ({"TELEGRAM_ALLOWED_USER_IDS": "123,456"}, True, True),
        ({"TELEGRAM_ALLOWED_USER_ID": "123", "TELEGRAM_ALLOWED_USER_IDS": "123"}, False, False),
        ({"TELEGRAM_ALLOWED_USER_ID": "123", "TELEGRAM_PRIMARY_BUYER_ID": "123"}, False, False),
    ],
)
def test_real_startup_path_respects_legacy_and_explicit_shared_configuration(
    inventory, monkeypatch, configuration, migrated, starts,
):
    path, _, repository, service, seed = inventory
    service.import_seeds([seed])
    if migrated:
        migrate_legacy_decisions(repository.session_factory)
    settings = TelegramSettings.from_environment(environment={
        "TELEGRAM_BOT_TOKEN": "test-token", "TELEGRAM_CHAT_ID": "test-chat", **configuration,
    })
    monkeypatch.setattr(control_runner.TelegramSettings, "from_environment", lambda: settings)
    monkeypatch.setattr(control_runner, "_DATABASE_PATH", path)
    monkeypatch.setattr(control_runner, "TelegramClient", lambda settings: FakeControlApi())
    workers = []
    monkeypatch.setattr(TelegramControlWorker, "run_forever", lambda self: workers.append(self))
    if starts:
        assert control_runner.main([]) == 0
        assert len(workers) == 1
    else:
        with pytest.raises(ValueError, match="explicit shared-buyer"):
            control_runner.main([])
        assert not workers


def test_domiporta_backfill_is_silent_after_migration_and_keeps_personal_decisions(
    inventory, monkeypatch,
):
    _, engine, repository, service, seed = inventory
    initialize_database(engine)  # Bootstrap is repeatable with both features present.
    migrate_legacy_decisions(repository.session_factory)
    monkeypatch.setenv("TELEGRAM_ALLOWED_USER_ID", str(BUYER))

    def forbidden(*args, **kwargs):
        pytest.fail("Seed backfill invoked monitoring events or recommendation delivery.")

    monkeypatch.setattr("app.database.repository.detect_listing_event", forbidden)
    monkeypatch.setattr(RecommendationService, "send", forbidden)
    assert service.import_seeds([seed]).created == 1
    decisions = BuyerDecisionService(repository.session_factory, [BUYER])
    controls = TelegramControlService(
        BuyerFollowupService(repository.session_factory), FakeControlApi(), allowed_user_id=BUYER,
    )
    controls.process_update(callback(1, 1, "FAVORITE"))
    assert decisions.get(1).decision_for(BUYER) is BuyerDecision.INTERESTED
    before = decisions.get(1)
    # Exercise the CLI import path with an explicitly isolated engine and lock.
    monkeypatch.setattr(backfill_cli, "create_database_engine", lambda: engine)
    monkeypatch.setattr(backfill_cli, "delivery_lock", nullcontext)
    assert backfill_cli.main(["--source", "domiporta", "--path", str(FIXTURE)]) == 0
    # A lower-price seed still never becomes a monitoring PRICE_DROP.
    lower = replace(seed, listing=seed.listing.model_copy(update={"price_pln": 800_000}))
    assert service.import_seeds([lower]).updated == 1
    assert decisions.get(1) == before
    assert "Buyer 1: Interested" in str(followup_reply_markup(repository, 1))
    with repository.session_factory() as session:
        assert all(record.inventory_origin == "SEEDED" for record in session.scalars(
            select(ListingRecord),
        ))
        for model in (PriceHistoryRecord, NotificationOutboxRecord, RecommendationRecord):
            assert session.scalar(select(func.count()).select_from(model)) == 0
        assert session.execute(text("PRAGMA foreign_key_check")).all() == []
