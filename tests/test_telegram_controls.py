"""Mocked coverage for private Telegram buyer follow-up controls."""

from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

from app.database import ListingRepository, create_database_engine, initialize_database
from app.database.models import (
    BuyerPropertyFollowup,
    ListingRecord,
    PropertyCluster,
    PropertyClusterMember,
    TelegramControlState,
)
from app.deduplication import MatchType
from app.recommendations.decisions import (
    BuyerDecision,
    BuyerDecisionService,
    migrate_legacy_decisions,
)
from app.recommendations.followup import BuyerFollowupService, FollowupStatus
from app.sources import MockSourceAdapter
from app.telegram.control import (
    TelegramControlService,
    TelegramControlStateService,
    TelegramControlWorker,
)
from app.telegram.control_runner import main as control_runner_main
from app.telegram.controls import build_followup_keyboard, parse_followup_callback
from app.telegram.settings import TelegramConfigurationError, TelegramSettings


@dataclass
class FakeControlApi:
    updates: list[dict[str, object]] = field(default_factory=list)
    answers: list[tuple[str, str]] = field(default_factory=list)
    refreshes: list[dict[str, object]] = field(default_factory=list)
    replies: list[tuple[int, str]] = field(default_factory=list)
    failures: int = 0
    edit_failures: int = 0

    def get_updates(self, *, offset: int, timeout: int) -> list[dict[str, object]]:
        if self.failures:
            self.failures -= 1
            raise RuntimeError("temporary bot failure with secret-token")
        return [item for item in self.updates if item.get("update_id", 0) >= offset]

    def answer_callback_query(self, callback_query_id: str, text: str) -> None:
        self.answers.append((callback_query_id, text))

    def edit_message_reply_markup(
        self, *, chat_id: int, message_id: int, reply_markup: dict[str, object]
    ) -> None:
        if self.edit_failures:
            self.edit_failures -= 1
            raise RuntimeError("edit failed with secret-token")
        self.refreshes.append(
            {"chat_id": chat_id, "message_id": message_id, "reply_markup": reply_markup}
        )

    def send_message_to_chat(self, chat_id: int, text: str) -> None:
        self.replies.append((chat_id, text))


def make_services(tmp_path: Path):
    engine = create_database_engine(f"sqlite:///{tmp_path / 'telegram-controls.db'}")
    initialize_database(engine)
    factory = sessionmaker(engine, expire_on_commit=False)
    migrate_legacy_decisions(factory)
    repository = ListingRepository(factory)
    api = FakeControlApi()
    controls = TelegramControlService(BuyerFollowupService(factory), api, allowed_user_id=123)
    return engine, factory, repository, api, controls, TelegramControlStateService(factory)


def seed(
    repository: ListingRepository, *, source: str = "mock", source_listing_id: str = "one"
) -> int:
    listing = (
        MockSourceAdapter()
        .fetch_listings()[0]
        .model_copy(update={"source": source, "source_listing_id": source_listing_id})
    )
    repository.upsert_observation(listing)
    with repository.session_factory() as session:
        return session.scalar(select(func.max(ListingRecord.id)))


def callback(
    update_id: int, listing_id: int, action: str, *, user_id: int = 123
) -> dict[str, object]:
    return {
        "update_id": update_id,
        "callback_query": {
            "id": f"callback-{update_id}",
            "from": {"id": user_id},
            "data": f"fu:{listing_id}:{action}",
            "message": {"chat": {"id": 99}, "message_id": 77},
        },
    }


def test_keyboard_is_compact_and_keeps_only_local_identity() -> None:
    keyboard = build_followup_keyboard(65)
    callback_values = [
        button["callback_data"] for row in keyboard["inline_keyboard"] for button in row
    ]

    assert all(len(value.encode("utf-8")) <= 64 for value in callback_values)
    assert "fu:65:CONTACTED" in callback_values
    assert all("title" not in value.lower() and "http" not in value for value in callback_values)
    assert parse_followup_callback("fu:65:FAVORITE") == (65, "FAVORITE")
    assert parse_followup_callback("fu:65:unknown") is None


def test_keyboard_uses_buyer_facing_labels_without_changing_callbacks() -> None:
    keyboard = build_followup_keyboard(65)
    buttons = {
        button["text"]: button["callback_data"]
        for row in keyboard["inline_keyboard"]
        for button in row
    }

    assert buttons["⭐ Interested"] == "fu:65:FAVORITE"
    assert buttons["📅 Book viewing"] == "fu:65:VIEWING"
    assert buttons["👀 Viewed"] == "fu:65:VIEWED"
    assert buttons["☎️ Contacted"] == "fu:65:CONTACTED"
    assert buttons["❓ Need info"] == "fu:65:NEEDS_INFO"
    assert buttons["🚫 Reject"] == "fu:65:REJECTED"
    assert "fu:65:VIEWING_BOOKED" not in buttons.values()


def test_keyboard_hides_invalid_actions_for_current_status() -> None:
    contacted = str(build_followup_keyboard(65, FollowupStatus.CONTACTED))
    viewing_booked = str(build_followup_keyboard(65, FollowupStatus.VIEWING_BOOKED))
    rejected = str(build_followup_keyboard(65, FollowupStatus.REJECTED))

    assert "fu:65:CONTACTED" not in contacted
    assert "fu:65:NEEDS_INFO" in contacted
    assert "fu:65:VIEWING" in contacted
    assert "fu:65:VIEWED" in viewing_booked
    assert "fu:65:REJECTED" in viewing_booked
    assert "fu:65:REJECTED" in rejected
    assert "fu:65:FAVORITE" in rejected


@pytest.mark.parametrize(
    ("action", "expected"),
    [
        ("NEEDS_INFO", FollowupStatus.NEEDS_INFO),
        ("CONTACTED", FollowupStatus.CONTACTED),
        ("FAVORITE", FollowupStatus.FAVORITE),
        ("REJECTED", FollowupStatus.REJECTED),
    ],
)
def test_authorized_callback_separates_personal_choice_from_shared_followup(
    tmp_path: Path, action: str, expected: FollowupStatus
) -> None:
    engine, _, repository, api, controls, state = make_services(tmp_path)
    listing_id = seed(repository)

    controls.process_update(callback(1, listing_id, action))

    if action == "CONTACTED":
        assert BuyerFollowupService(repository.session_factory).get(listing_id).status is expected
        assert api.answers[-1] == ("callback-1", f"Follow-up: {expected.value}")
    else:
        personal = BuyerDecision("INTERESTED" if action == "FAVORITE" else action)
        assert (
            BuyerDecisionService(repository.session_factory, [123])
            .get(listing_id)
            .decision_for(123)
            is personal
        )
        assert (
            BuyerFollowupService(repository.session_factory).get(listing_id).status
            is FollowupStatus.NEW
        )
        assert api.answers[-1] == ("callback-1", f"Your decision: {personal.value}")
    refreshed = api.refreshes[-1]["reply_markup"]
    workflow = expected if action == "CONTACTED" else FollowupStatus.NEW
    assert f"Follow-up: {workflow.value.replace('_', ' ')}" in str(refreshed)
    engine.dispose()


def test_valid_later_transition_can_mark_booked_viewing_as_viewed(tmp_path: Path) -> None:
    engine, _, repository, api, controls, _ = make_services(tmp_path)
    listing_id = seed(repository)
    service = BuyerFollowupService(repository.session_factory)
    service.book_viewing(listing_id, datetime(2026, 9, 21, 16, 30, tzinfo=UTC))

    controls.process_update(callback(1, listing_id, "VIEWED"))

    assert service.get(listing_id).status is FollowupStatus.VIEWED
    assert api.answers[-1] == ("callback-1", "Follow-up: VIEWED")
    assert "fu:" in str(api.refreshes[-1]["reply_markup"])
    engine.dispose()


def test_authorized_viewed_command_marks_property_viewed(tmp_path: Path) -> None:
    engine, _, repository, api, controls, _ = make_services(tmp_path)
    listing_id = seed(repository)

    controls.process_update(
        {
            "message": {
                "from": {"id": 123},
                "chat": {"id": 99},
                "text": f"/viewed {listing_id}",
            }
        }
    )

    assert (
        BuyerFollowupService(repository.session_factory).get(listing_id).status
        is FollowupStatus.VIEWED
    )
    assert "VIEWED" in api.replies[-1][1]
    engine.dispose()


def test_unauthorized_callback_cannot_mutate(tmp_path: Path) -> None:
    engine, factory, repository, api, controls, _ = make_services(tmp_path)
    listing_id = seed(repository)

    controls.process_update(callback(1, listing_id, "CONTACTED", user_id=999))

    assert BuyerFollowupService(factory).get(listing_id).status is FollowupStatus.NEW
    assert api.answers == [("callback-1", "Not authorized.")]
    with factory() as session:
        assert session.scalar(select(func.count()).select_from(BuyerPropertyFollowup)) == 0
    engine.dispose()


def test_unauthorized_viewing_command_cannot_mutate(tmp_path: Path) -> None:
    engine, factory, repository, api, controls, _ = make_services(tmp_path)
    listing_id = seed(repository)

    controls.process_update(
        {
            "message": {
                "from": {"id": 999},
                "chat": {"id": 99},
                "text": f"/viewing {listing_id} 2026-09-21 18:30",
            }
        }
    )

    assert BuyerFollowupService(factory).get(listing_id).status is FollowupStatus.NEW
    assert api.replies == []
    with factory() as session:
        assert session.scalar(select(func.count()).select_from(BuyerPropertyFollowup)) == 0
    engine.dispose()


def test_repeated_callback_is_idempotent(tmp_path: Path) -> None:
    engine, factory, repository, api, controls, _ = make_services(tmp_path)
    listing_id = seed(repository)

    controls.process_update(callback(1, listing_id, "CONTACTED"))
    controls.process_update(callback(2, listing_id, "CONTACTED"))

    with factory() as session:
        assert session.scalar(select(func.count()).select_from(BuyerPropertyFollowup)) == 1
    assert len(api.answers) == 2
    engine.dispose()


def test_malformed_callback_is_acknowledged_without_mutation(tmp_path: Path) -> None:
    engine, factory, repository, api, controls, _ = make_services(tmp_path)
    listing_id = seed(repository)

    controls.process_update(
        {
            "callback_query": {
                "id": "callback-1",
                "from": {"id": 123},
                "data": "bad-callback",
            }
        }
    )

    assert BuyerFollowupService(factory).get(listing_id).status is FollowupStatus.NEW
    assert api.answers == [("callback-1", "Unsupported action.")]
    engine.dispose()


def test_refresh_failure_does_not_undo_status_or_log_secret(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    engine, factory, repository, api, controls, _ = make_services(tmp_path)
    listing_id = seed(repository)
    api.edit_failures = 1

    controls.process_update(callback(1, listing_id, "CONTACTED"))

    assert BuyerFollowupService(factory).get(listing_id).status is FollowupStatus.CONTACTED
    assert "RuntimeError" in caplog.text
    assert "secret-token" not in caplog.text
    engine.dispose()


def test_viewing_button_does_not_fabricate_datetime(tmp_path: Path) -> None:
    engine, factory, repository, api, controls, _ = make_services(tmp_path)
    listing_id = seed(repository)

    controls.process_update(callback(1, listing_id, "VIEWING"))

    assert "Send /viewing" in api.answers[-1][1]
    with factory() as session:
        assert session.scalar(select(func.count()).select_from(BuyerPropertyFollowup)) == 0
    engine.dispose()


def test_viewing_command_books_warsaw_datetime_and_invalid_input_is_safe(tmp_path: Path) -> None:
    engine, _, repository, api, controls, _ = make_services(tmp_path)
    listing_id = seed(repository)

    controls.process_update(
        {
            "message": {
                "from": {"id": 123},
                "chat": {"id": 99},
                "text": f"/viewing {listing_id} 2026-09-21 18:30",
            }
        }
    )
    controls.process_update(
        {
            "message": {
                "from": {"id": 123},
                "chat": {"id": 99},
                "text": "/viewing 999 2026-09-21 18:30",
            }
        }
    )

    snapshot = BuyerFollowupService(repository.session_factory).get(listing_id)
    assert snapshot.status is FollowupStatus.VIEWING_BOOKED
    assert snapshot.viewing_at == datetime(2026, 9, 21, 16, 30, tzinfo=UTC)
    assert "VIEWING_BOOKED" in api.replies[0][1]
    assert "Invalid property or viewing time" in api.replies[1][1]
    engine.dispose()


def test_confirmed_duplicates_share_callback_state_but_possible_records_do_not(
    tmp_path: Path,
) -> None:
    engine, factory, repository, _, controls, _ = make_services(tmp_path)
    first = seed(repository, source="source-a", source_listing_id="a")
    second = seed(repository, source="source-b", source_listing_id="b")
    third = seed(repository, source="source-c", source_listing_id="c")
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

    controls.process_update(callback(1, first, "FAVORITE"))

    service = BuyerDecisionService(factory, [123])
    assert service.get(second).decision_for(123) is BuyerDecision.INTERESTED
    assert service.get(third).decision_for(123) is None
    engine.dispose()


def test_worker_persists_offset_and_ignores_old_or_malformed_updates(tmp_path: Path) -> None:
    engine, factory, repository, api, controls, state = make_services(tmp_path)
    listing_id = seed(repository)
    api.updates = [
        {"update_id": 4, "callback_query": {"id": "bad"}},
        callback(5, listing_id, "NEEDS_INFO"),
    ]
    worker = TelegramControlWorker(api, controls, state)

    assert worker.run_once() == 2
    assert state.last_update_id() == 5
    assert (
        BuyerDecisionService(factory, [123]).get(listing_id).decision_for(123)
        is BuyerDecision.NEEDS_INFO
    )
    assert worker.run_once() == 0
    with factory() as session:
        assert session.get(TelegramControlState, 1).last_update_id == 5
    engine.dispose()


def test_worker_retries_transient_failure_with_backoff(tmp_path: Path) -> None:
    engine, _, _, api, controls, state = make_services(tmp_path)
    api.failures = 1
    pauses: list[int] = []
    worker = TelegramControlWorker(api, controls, state, sleep=pauses.append)

    with pytest.raises(RuntimeError):
        worker.run_once()
    assert pauses == []

    # The forever loop owns backoff; interrupt after the successful retry.
    def stop_after_retry(seconds: int) -> None:
        pauses.append(seconds)
        raise KeyboardInterrupt

    api.failures = 1
    worker = TelegramControlWorker(api, controls, state, sleep=stop_after_retry)
    worker.run_forever()
    assert pauses == [2]
    engine.dispose()


def test_control_settings_requires_safe_numeric_authorized_user() -> None:
    settings = TelegramSettings.from_environment(
        environment={
            "TELEGRAM_BOT_TOKEN": "test-token",
            "TELEGRAM_CHAT_ID": "1",
            "TELEGRAM_ALLOWED_USER_ID": "123",
        }
    )
    assert settings.require_allowed_user_id() == 123
    with pytest.raises(TelegramConfigurationError, match="TELEGRAM_ALLOWED_USER_ID"):
        TelegramSettings("test-token", "1").require_allowed_user_id()


def test_control_runner_dry_run_consumes_no_updates(capsys: pytest.CaptureFixture[str]) -> None:
    assert control_runner_main(["--dry-run"]) == 0
    output = capsys.readouterr().out
    assert "no updates were consumed" in output
