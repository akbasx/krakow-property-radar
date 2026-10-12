"""Buyer-action sends share persisted controls; previews cannot change buyer state."""

import hashlib
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

from app.config_loader import load_search_profile
from app.database import ListingRepository, create_database_engine, initialize_database
from app.database.models import BuyerPropertyFollowup, PropertyCluster, PropertyClusterMember
from app.deduplication import MatchType, compare_listings
from app.recommendations.followup import BuyerFollowupService
from app.recommendations.formatter import format_recommendation
from app.recommendations.service import RecommendationService
from app.sources import MockSourceAdapter
from app.telegram import TelegramClient
from app.telegram.controls import build_followup_keyboard, followup_reply_markup


@pytest.fixture
def inventory(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Test attempted real Telegram delivery")

    monkeypatch.setattr(TelegramClient, "send_message", forbidden)
    path = tmp_path / "inventory.db"
    engine = create_database_engine(f"sqlite:///{path}")
    initialize_database(engine)
    repository = ListingRepository(sessionmaker(engine, expire_on_commit=False))
    listing = MockSourceAdapter().fetch_listings()[0]
    listing = listing.model_copy(update={
        "street": "Testowa", "description": f"Testowa, {listing.city}",
    })
    repository.upsert_observation(listing)
    service = RecommendationService(repository, load_search_profile("config/search_profile.yaml"))
    yield path, repository, service, listing
    engine.dispose()


def test_manual_listing_send_resolves_source_identity_and_attaches_all_controls(inventory):
    _, repository, service, _ = inventory
    candidate = service.buyer_ranking_candidates(limit=1)[0]
    # A cached candidate ID must never select another property's follow-up controls.
    candidate = replace(candidate, database_id=999999)
    messages = []
    sender = SimpleNamespace(send_message=lambda text, **kwargs: messages.append((text, kwargs)))
    assert service.send([candidate], sender) == 1
    assert messages[0][0] == format_recommendation(candidate)
    markup = messages[0][1]["reply_markup"]
    assert markup == followup_reply_markup(repository, 1)
    buttons = {button["text"]: button["callback_data"]
               for row in markup["inline_keyboard"] for button in row}
    assert buttons == {
        "Follow-up: NEW": "fu:1:STATUS",
        "❓ Need info": "fu:1:NEEDS_INFO",
        "☎️ Contacted": "fu:1:CONTACTED",
        "📅 Book viewing": "fu:1:VIEWING",
        "👀 Viewed": "fu:1:VIEWED",
        "⭐ Interested": "fu:1:FAVORITE",
        "🚫 Reject": "fu:1:REJECTED",
    }
    with repository.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(BuyerPropertyFollowup)) == 0


def test_unpersisted_recommendation_fails_before_send_or_translation(inventory):
    _, _, service, _ = inventory
    candidate = service.buyer_ranking_candidates(limit=1)[0]
    candidate = replace(candidate, listing=candidate.listing.model_copy(update={
        "source_listing_id": "not-persisted",
    }))

    def forbidden(*args, **kwargs):
        pytest.fail("Unpersisted recommendation attempted delivery/translation")

    with pytest.raises(LookupError, match="persisted listing"):
        service.send([candidate], SimpleNamespace(send_message=forbidden),
                     translation=SimpleNamespace(get_or_translate=forbidden))


@pytest.mark.parametrize("confirmed", [False, True])
def test_shared_keyboard_preserves_confirmed_vs_possible_identity(inventory, confirmed):
    _, repository, service, listing = inventory
    sibling = listing.model_copy(update={"source_listing_id": "sibling"})
    assert compare_listings(listing, sibling).match_type is MatchType.POSSIBLE
    repository.upsert_observation(sibling)
    if confirmed:
        now = datetime.now(UTC)
        with repository.session_factory.begin() as session:
            cluster = PropertyCluster(created_at=now, updated_at=now)
            session.add(cluster)
            session.flush()
            for listing_id in (1, 2):
                session.add(PropertyClusterMember(
                    cluster_id=cluster.id, listing_id=listing_id,
                    match_type="EXACT", match_score=100, evidence_json="[]", created_at=now,
                ))
    first = followup_reply_markup(repository, 1)
    second = followup_reply_markup(repository, 2)
    assert (first == second) is confirmed
    snapshot = BuyerFollowupService(repository.session_factory).get(2)
    assert second == build_followup_keyboard(snapshot.listing_id, snapshot.status)
    candidate = replace(service.buyer_ranking_candidates(limit=1)[0], listing=sibling)
    delivered = []
    service.send([candidate], SimpleNamespace(
        send_message=lambda text, **kwargs: delivered.append(kwargs["reply_markup"])
    ))
    assert delivered == [second]
    assert len(repository.list_listings()) == 2


def test_keyboard_read_and_recommendation_preview_are_read_only(inventory):
    path, _, service, _ = inventory
    candidate = service.buyer_ranking_candidates(limit=1)[0]
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    engine = create_database_engine(f"sqlite:///file:{path.as_posix()}?mode=ro&uri=true")
    try:
        repository = ListingRepository(sessionmaker(engine, expire_on_commit=False))
        assert followup_reply_markup(repository, 1) == build_followup_keyboard(1)
        text = format_recommendation(candidate)
        assert "fu:" not in text
        assert "inline_keyboard" not in text
        assert hashlib.sha256(path.read_bytes()).hexdigest() == before
    finally:
        engine.dispose()
