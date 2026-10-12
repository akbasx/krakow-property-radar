"""V2 browsing on disposable inventory and a fake API; never live buyer mutations."""

import json
from dataclasses import replace
from datetime import UTC, datetime

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from app.config_loader import load_search_profile
from app.database import ListingRepository, create_database_engine, initialize_database
from app.models.property_listing import PropertyCondition
from app.recommendations.decisions import (
    BuyerDecision,
    BuyerDecisionService,
    migrate_legacy_decisions,
)
from app.recommendations.followup import BuyerFollowupService, FollowupStatus
from app.recommendations.formatter import format_top20_candidate
from app.recommendations.service import RecommendationService
from app.telegram.client import TelegramClient
from app.telegram.control import TelegramControlService
from app.telegram.settings import TelegramSettings
from app.telegram.top20 import (
    Top20Browser,
    build_snapshot,
    html_units,
    page_context,
    parse_navigation,
    save_snapshot,
)
from tests.test_recommendations import listing
from tests.test_telegram_controls import FakeControlApi, callback


class CardApi(FakeControlApi):
    def send_card(self, chat_id, text, *, reply_markup):
        self.replies.append((chat_id, text))
        return {"message_id": 77, "chat": {"id": chat_id}}

    def edit_message_text(self, **payload):
        self.refreshes.append(payload)


@pytest.fixture
def setup(tmp_path):
    path = tmp_path / "v2.db"
    engine = create_database_engine(f"sqlite:///{path.as_posix()}")
    initialize_database(engine)
    factory = sessionmaker(engine, expire_on_commit=False)
    repository = ListingRepository(factory)
    for index in range(24):
        repository.upsert_observation(listing(
            source_listing_id=str(index), area_m2=100.0 + index,
            price_pln=600_000 + index * 1_000, condition=PropertyCondition.MODERN,
        ))
    migrate_legacy_decisions(factory, primary_buyer_id=101)
    service = RecommendationService(repository, load_search_profile("config/search_profile.yaml"))
    decisions = BuyerDecisionService(factory, (101, 202))
    followups = BuyerFollowupService(factory)
    api = CardApi()
    browser = Top20Browser(api, followups, decisions, labels={101: "Primary", 202: "Partner"},
                           directory=tmp_path / "cards", database=path)
    controls = TelegramControlService(followups, api, allowed_user_ids=(101, 202),
                                      top20=browser)
    yield path, service, browser, controls
    engine.dispose()


@pytest.mark.parametrize("changes,expected", [
    ({"has_parking": None}, "Parking unknown"),
    ({"condition": None, "description": None}, "Condition unknown"),
    ({"condition": PropertyCondition.DEVELOPER_STANDARD}, "interior finishing required"),
    ({"parking_description": "Mandatory garage price 20000 PLN"}, "Mandatory parking: +20,000"),
    ({"parking_description": "Optional garage price 30000 PLN"}, "Optional parking: +30,000"),
    ({"city": "Skawina"}, "Outside Kraków"),
    ({"price_pln": 199_000, "title": "udział w domu"}, "scope"),
])
def test_card_facts_and_cautions(setup, changes, expected):
    _, service, _, _ = setup
    candidate = service.candidates(buyer_report=True)[0]
    value = candidate.listing.model_copy(update=changes)
    filtered = service.filter.evaluate(value)
    opportunity = service.scorer.score(value, filtered)
    assessment = service.buyer_assessor.assess(value, filtered, opportunity, None)
    changed = replace(candidate, listing=value, opportunity=opportunity,
                      buyer_assessment=assessment, possible_duplicate_ids=(999,))
    before = value.model_dump()
    text = format_top20_candidate(changed, rank=2, total=20)
    assert expected.casefold() in text.casefold()
    assert "Likely duplicate (not confirmed): DB 999" in text
    assert "#2/20" in text and "PLN/m²" in text and "Year:" in text
    assert "Apartment" in text
    assert value.model_dump() == before
    assert html_units(text) < 4096


def test_snapshot_matches_existing_order_and_never_writes_inventory(setup):
    path, service, browser, _ = setup
    now = datetime.now(UTC)
    before = path.read_bytes()
    expected = [c.database_id for c in service.buyer_ranking_candidates(limit=20, now=now)]
    first = build_snapshot(path, "config/search_profile.yaml", now=now)
    second = build_snapshot(path, "config/search_profile.yaml", now=now)
    assert [c["listing_id"] for c in first["cards"]] == expected
    assert len(first["cards"]) == 20 and first == second
    token = save_snapshot(first, browser.directory)
    for index in range(20):
        text, markup = browser.page(token, index)
        assert html_units(text) <= 4096
        assert page_context({"reply_markup": markup}) == (token, index)
        assert all(len(b["callback_data"].encode()) <= 64
                   for row in markup["inline_keyboard"] for b in row)
    assert path.read_bytes() == before  # includes raw, derived, manual facts, choices and history


def test_ranking_releases_production_reader_before_scoring(setup, monkeypatch):
    path, service, browser, _ = setup
    original = RecommendationService.buyer_ranking_candidates

    def rank(self, **kwargs):
        # A production commit must succeed while expensive scoring runs on its copy.
        with service.repository.session_factory.begin() as session:
            session.execute(text("UPDATE listings SET title=title"))
        return original(self, **kwargs)

    monkeypatch.setattr(RecommendationService, "buyer_ranking_candidates", rank)
    assert len(build_snapshot(path, browser.profile)["cards"]) == 20


def test_similar_quote_is_disclosed_without_hiding_either_offer(setup):
    path, service, browser, _ = setup
    baseline = service.candidates(buyer_report=True)[0].listing
    service.repository.upsert_observation(baseline.model_copy(update={
        "source_listing_id": "another-unit", "title": "Loft with two floors"
    }))
    result = build_snapshot(path, browser.profile)
    matching = [c for c in result["cards"] if c["price_pln"] == baseline.price_pln]
    assert len(matching) == 2
    assert all("possible same unit" in c["html"] for c in matching)


def test_personal_shared_actions_refresh_body_and_preserve_navigation(setup):
    _, _, browser, controls = setup
    token, snapshot = browser.generate()
    identity = snapshot["cards"][0]["listing_id"]
    _, markup = browser.page(token, 0)
    buttons = [b["callback_data"] for row in markup["inline_keyboard"] for b in row]
    assert all(f"fu:{identity}:{action}" in buttons for action in (
        "FAVORITE", "REJECTED", "NEEDS_INFO", "CONTACTED", "VIEWING", "VIEWED"
    ))
    for actor, action in ((101, "FAVORITE"), (202, "NEEDS_INFO"), (202, "CONTACTED")):
        update = callback(1, identity, action, user_id=actor)
        update["callback_query"]["message"]["reply_markup"] = markup
        controls.process_update(update)
    text = browser.api.refreshes[-1]["text"]
    assert "Primary: ⭐ Interested" in text and "Partner: ❓ Need info" in text
    assert "Household: ☎️ Contacted" in text
    assert page_context({"reply_markup": browser.api.refreshes[-1]["reply_markup"]}) == (token, 0)
    before = browser.followups.get(identity)
    controls.process_update(update)
    assert browser.followups.get(identity) == before
    choices = browser.decisions.get(identity)
    assert choices.decision_for(101) is BuyerDecision.INTERESTED
    assert choices.decision_for(202) is BuyerDecision.NEEDS_INFO
    browser.followups.book_viewing(identity, datetime(2026, 11, 1, 12, tzinfo=UTC))
    assert "Household: 📅 Viewing booked" in browser.page(token, 0)[0]
    browser.followups.set_status(identity, FollowupStatus.VIEWED)
    assert "Household: 👀 Viewed" in browser.page(token, 0)[0]


def test_navigation_and_command_fail_closed_for_unauthorized_user(setup):
    _, _, browser, controls = setup
    token, snapshot = browser.generate()
    identity = snapshot["cards"][0]["listing_id"]
    update = callback(1, identity, "FAVORITE", user_id=303)
    update["callback_query"]["data"] = f"top:{token}:1"
    controls.process_update(update)
    assert not browser.api.refreshes and "Not authorized" in browser.api.answers[-1][1]
    controls.process_update({"message": {"from": {"id": 303}, "chat": {"id": 99},
                                         "text": "/top20"}})
    assert not browser.api.replies
    update["callback_query"]["from"]["id"] = 202
    controls.process_update(update)
    assert "#2/20" in browser.api.refreshes[-1]["text"]
    assert not browser.api.replies  # navigation edits, never sends additional cards
    controls.process_update({"message": {"from": {"id": 101}, "chat": {"id": 99},
                                         "text": "/top20"}})
    assert len(browser.api.replies) == 1


@pytest.mark.parametrize("value", ["top:../secret:1", "top:a" * 100, "top:abcdefabcdefabcd:20",
                                   "top:abcdefabcdefabcd:-1", None])
def test_malformed_navigation(value):
    assert parse_navigation(value) is None


def test_large_unicode_html_values_fit_and_are_escaped(setup):
    _, service, _, _ = setup
    candidate = service.candidates(buyer_report=True)[0]
    assessment = replace(candidate.buyer_assessment, positives=("😀<&>" * 300,) * 4,
                         cautions=tuple(str(i) + "😀<&>" * 300 for i in range(14)))
    candidate = replace(candidate, listing=candidate.listing.model_copy(
        update={"title": "<script>😀" * 300}), buyer_assessment=assessment)
    text = format_top20_candidate(candidate, rank=1, total=20)
    assert "<script>" not in text and "&lt;script&gt;" in text
    assert html_units(text) < 3500


def test_client_edit_and_unchanged_refresh_are_safe():
    requests = []

    def handler(request):
        requests.append(json.loads(request.content))
        return httpx.Response(400, json={"ok": False,
            "description": "Bad Request: message is not modified"}, request=request)

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        client = TelegramClient(TelegramSettings("secret", "chat"), http_client=http)
        client.edit_message_text(chat_id=99, message_id=77, text="Card", reply_markup={})
    assert requests[0]["parse_mode"] == "HTML"
    assert requests[0]["link_preview_options"] == {"is_disabled": True}
