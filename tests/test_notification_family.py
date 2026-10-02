"""Notification noise reduction preserves distinct choices, events and inventory."""

import hashlib
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.config_loader import load_search_profile
from app.database import ListingRepository, create_database_engine, initialize_database
from app.database.models import ListingRecord, NotificationOutboxRecord, PropertyClusterMember
from app.deduplication import MatchType, compare_listings
from app.events import ListingEventType
from app.filters import HardFilterEngine
from app.gmail import ParsedEmailResult
from app.models.property_listing import PropertyCondition
from app.monitoring.gmail_runner import format_summary, run_gmail_batch
from app.monitoring.notification_family_audit import main as audit_main
from app.scoring import BuyerAssessment, RecommendationClass, RecommendationConfidence
from app.sources import MockSourceAdapter
from app.telegram import TelegramClient, TelegramNotificationService
from app.telegram.notification_family import (
    FamilyMember,
    NotificationFamilyService,
    materially_better,
    notification_families,
    representative_key,
    same_notification_family,
)

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 10, 2, 10, tzinfo=UTC)


@pytest.fixture
def profile():
    return load_search_profile(ROOT / "config/search_profile.yaml")


@pytest.fixture
def repository(tmp_path):
    engine = create_database_engine(f"sqlite:///{tmp_path / 'family.db'}")
    initialize_database(engine)
    yield ListingRepository(sessionmaker(engine, expire_on_commit=False))
    engine.dispose()


@pytest.fixture
def listing():
    return MockSourceAdapter().fetch_listings()[0].model_copy(update={
        "source": "otodom", "source_listing_id": "unit-a",
        "title": "Najtańsze 4 pokoje + Promocja NA GARAŻ! Zapraszam na prezentację",
        "description": "Lipowa, Ruczaj, Dębniki, Kraków, małopolskie\nDeweloperski",
        "city": "Kraków", "district": "Dębniki", "street": "Lipowa",
        "price_pln": 650_000, "area_m2": 80.0, "rooms": 4, "floor": 0,
        "construction_year": 2026, "condition": PropertyCondition.MODERN,
        "has_parking": True, "has_garden": True, "has_balcony": True,
        "has_terrace": True, "elevator": True, "fetched_at": NOW,
    })


def assessment(score=80, tier=RecommendationClass.STRONG_CANDIDATE, confidence=None):
    return BuyerAssessment(
        personal_score=score, value_adjustment=0, ranking_score=score,
        recommendation_class=tier,
        confidence=confidence or RecommendationConfidence.HIGH,
        detected_condition=PropertyCondition.MODERN, positives=(), cautions=(),
    )


def member(listing, database_id=1, score=80):
    return FamilyMember(database_id, listing, assessment(score))


def sibling(listing, **changes):
    return listing.model_copy(update={"source_listing_id": "unit-b", **changes})


def test_strong_possible_family_is_distinct_and_not_confirmed(listing):
    other = sibling(listing)
    match = compare_listings(listing, other)
    assert match.match_type is MatchType.POSSIBLE
    assert match.auto_cluster is False
    assert same_notification_family(member(listing), member(other, 2))
    assert listing.source_listing_id != other.source_listing_id
    assert compare_listings(listing, listing).match_type is MatchType.EXACT
    assert not same_notification_family(member(listing), member(listing, 2))
    assert not same_notification_family(
        replace(member(listing), cluster_id=7), replace(member(other, 2), cluster_id=7)
    )


@pytest.mark.parametrize("changes", [
    {"floor": 1}, {"has_garden": False}, {"has_parking": False}, {"rooms": 3},
    {"area_m2": 82.0}, {"price_pln": 700_000}, {"has_balcony": False},
    {"has_terrace": False}, {"street": "Inna"}, {"elevator": False},
    {"condition": PropertyCondition.NEEDS_RENOVATION},
    {"title": "Zupełnie inny projekt – 4 pokoje, garaż i ogród"},
    {"description": "Inna, Ruczaj, Dębniki, Kraków, małopolskie"},
    {"source": "morizon"},
])
def test_materially_distinct_same_neighborhood_units_are_not_grouped(listing, changes):
    assert not same_notification_family(member(listing), member(sibling(listing, **changes), 2))


def test_generic_title_and_city_only_context_do_not_form_family(listing):
    generic = listing.model_copy(update={
        "title": "Przestronne jasne nowoczesne mieszkanie 4 pokoje"
    })
    assert compare_listings(generic, sibling(generic)).match_type is MatchType.POSSIBLE
    assert not same_notification_family(member(generic), member(sibling(generic), 2))
    features = listing.model_copy(update={
        "title": "Nowe mieszkanie 4 pokoje balkon taras garaż ogród winda"
    })
    assert not same_notification_family(member(features), member(sibling(features), 2))
    vague = listing.model_copy(update={"description": "Kraków, małopolskie"})
    assert not same_notification_family(member(vague), member(sibling(vague), 2))
    city_only = listing.model_copy(update={"description": "Kraków, Kraków, małopolskie"})
    assert not same_notification_family(member(city_only), member(sibling(city_only), 2))


def test_complete_link_and_selection_are_deterministic(listing):
    a = member(listing, 1)
    b = member(sibling(listing, area_m2=80.15), 2)
    c = member(sibling(listing, source_listing_id="unit-c", area_m2=80.30), 3)
    assert same_notification_family(a, b) and same_notification_family(b, c)
    assert not same_notification_family(a, c)
    groups = notification_families([c, b, a])
    assert [[m.database_id for m in group] for group in groups] == [[1, 2]]
    assert groups == notification_families([a, c, b])
    better = replace(b, assessment=assessment(90))
    assert min([a, better], key=representative_key) is better
    tied = replace(b, listing=sibling(listing))
    assert min([tied, a], key=representative_key) is a


@pytest.mark.parametrize(("change", "expected"), [
    ({"score": 89}, False), ({"score": 90}, True),
    ({"score": 90, "confidence": RecommendationConfidence.LOW}, False),
    ({"tier": RecommendationClass.STRONG_CANDIDATE}, True),
])
def test_tier_score_and_evidence_improvement_rule(listing, change, expected):
    prior = member(listing)
    if "tier" in change:
        prior = replace(prior, assessment=assessment(tier=RecommendationClass.WORTH_REVIEWING))
    current = replace(member(sibling(listing), 2), assessment=assessment(**change))
    assert materially_better(current, prior) is expected


def test_verified_fact_and_price_improvements_are_relative_to_representative(listing):
    unknown = listing.model_copy(update={"has_parking": None, "has_garden": None})
    assert materially_better(member(sibling(listing), 2), member(unknown))
    assert materially_better(
        member(sibling(listing, price_pln=646_750), 2), member(listing)
    )  # Exactly 0.5% of representative asking price.
    assert not materially_better(
        member(sibling(listing, price_pln=646_751), 2), member(listing)
    )
    assert not materially_better(
        member(sibling(listing, price_pln=650_100), 2), member(listing)
    )  # Even if this sibling dropped from a much higher own earlier price.


class Provider:
    def __init__(self, listings):
        self.listings = listings

    def fetch_email_results(self):
        return [ParsedEmailResult("fixture", "fixture", self.listings, observed_at=NOW)]


class Sender:
    def __init__(self):
        self.messages = []

    def send_message(self, message, *, reply_markup=None):
        self.messages.append(message)


def run(repository, profile, sender, listings, *, dry_run=False):
    return run_gmail_batch(
        Provider(listings), HardFilterEngine(profile), repository,
        None if dry_run else TelegramNotificationService(sender), dry_run=dry_run,
    )


def test_first_delivery_then_sibling_and_own_drop_preserve_history(
    repository, profile, listing
):
    sender = Sender()
    first = listing.model_copy(update={"price_pln": 645_000})
    other = sibling(listing, price_pln=651_000)
    assert run(repository, profile, sender, [first]).telegram_sent == 1
    second = run(repository, profile, sender, [other])
    assert second.telegram_sent == 0
    assert "suppressed_same_project_family" in format_summary(second)
    assert "recent_family_representative=DB1" in second.policy_skips[0][1]
    dropped = sibling(listing, price_pln=647_500)
    drop = run(repository, profile, sender, [dropped])
    assert drop.event_counts[ListingEventType.PRICE_DROP] == 1
    assert drop.telegram_sent == 0
    assert "suppressed_same_project_family" in drop.policy_skips[0][1]
    tiny = run(repository, profile, sender, [sibling(listing, price_pln=647_499)])
    assert "meaningful notification threshold" in tiny.policy_skips[0][1]
    history = repository.get_price_history(other.source, other.source_listing_id)
    assert [(r.previous_price_pln, r.new_price_pln) for r in history] == [
        (651_000, 647_500), (647_500, 647_499)
    ]
    with repository.session_factory() as session:
        assert len(session.scalars(select(ListingRecord)).all()) == 2
        assert len(session.scalars(select(PropertyClusterMember)).all()) == 2
        assert len(session.scalars(select(NotificationOutboxRecord)).all()) == 1
    assert len(sender.messages) == 1


def test_batch_prefers_more_useful_rep_independent_of_input_order(repository, profile, listing):
    sender = Sender()
    dearer = sibling(listing, price_pln=650_100)
    summary = run(repository, profile, sender, [dearer, listing])
    assert summary.telegram_sent == 1
    assert summary.telegram_skipped == 1
    with repository.session_factory() as session:
        outbox = session.scalars(select(NotificationOutboxRecord)).one()
        delivered = session.get(ListingRecord, outbox.listing_id)
        assert delivered.source_listing_id == listing.source_listing_id


def test_higher_tier_sibling_breaks_recent_delivery_cooldown(
    repository, profile, listing, monkeypatch
):
    from app.scoring import BuyerAssessmentService

    def assess(self, candidate, *args):
        if candidate.source_listing_id == "unit-a":
            return assessment(66, tier=RecommendationClass.WORTH_REVIEWING)
        return assessment(80)

    monkeypatch.setattr(BuyerAssessmentService, "assess", assess)
    sender = Sender()
    assert run(repository, profile, sender, [listing]).telegram_sent == 1
    assert run(repository, profile, sender, [sibling(listing)]).telegram_sent == 1
    assert len(sender.messages) == 2


def test_failure_does_not_suppress_successful_sibling(repository, profile, listing):
    class FailsFirst(Sender):
        attempts = 0

        def send_message(self, message, *, reply_markup=None):
            self.attempts += 1
            if self.attempts == 1:
                raise RuntimeError("fixture transport failure")
            super().send_message(message, reply_markup=reply_markup)

    sender = FailsFirst()
    summary = run(repository, profile, sender, [listing, sibling(listing)])
    assert summary.errors
    assert summary.telegram_sent == 1
    assert len(sender.messages) == 1
    with repository.session_factory() as session:
        assert sorted(session.scalars(select(NotificationOutboxRecord.status)).all()) == [
            "DELIVERED", "PENDING"
        ]


@pytest.mark.parametrize(("hours", "status", "allowed"), [
    (23, "DELIVERED", False), (24, "DELIVERED", True),
    (25, "DELIVERED", True), (1, "PENDING", True), (-1, "DELIVERED", True),
])
def test_only_successful_recent_delivery_starts_cooldown(
    repository, profile, listing, hours, status, allowed
):
    for observation in (listing, sibling(listing)):
        repository.upsert_observation(observation)
    with repository.session_factory.begin() as session:
        session.add(NotificationOutboxRecord(
            listing_id=1, event_key="fixture", event_type="NEW", rendered_message="fixture",
            status=status, created_at=NOW, delivered_at=NOW - timedelta(hours=hours),
        ))
    family = NotificationFamilyService(repository, profile, now=NOW)
    assert family.evaluate(family.members[2]).should_notify is allowed
    # The same listing's meaningful event is not a sibling event.
    assert family.evaluate(family.members[1]).should_notify


def test_cooldown_expiry_allows_later_legitimate_drop(repository, profile, listing):
    sender = Sender()
    run(repository, profile, sender, [listing, sibling(listing)])
    with repository.session_factory.begin() as session:
        outbox = session.scalars(select(NotificationOutboxRecord)).one()
        outbox.delivered_at = datetime.now(UTC) - timedelta(hours=25)
    dropped = sibling(listing, price_pln=646_500)
    summary = run(repository, profile, sender, [dropped])
    assert summary.event_counts[ListingEventType.PRICE_DROP] == 1
    assert summary.telegram_sent == 1


@pytest.mark.parametrize("case", ["worth", "low", "outside"])
def test_existing_buyer_policy_precedes_family_layer(repository, profile, listing, case):
    changes = {
        "worth": {"price_pln": 890_000, "area_m2": 61.0, "has_parking": None,
                  "construction_year": None, "condition": None},
        "low": {"price_pln": 895_000, "area_m2": 60.1, "has_parking": None,
                "construction_year": None, "condition": None, "has_garden": None},
        "outside": {"city": "Myślenice", "description": "Rynek, Myślenice, małopolskie"},
    }[case]
    first = listing.model_copy(update=changes)
    sender = Sender()
    summary = run(repository, profile, sender, [first, sibling(first)])
    assert sender.messages == []
    assert summary.telegram_sent == 0
    assert all("suppressed_same_project_family" not in reason for _, reason in summary.policy_skips)


def test_dry_run_models_siblings_without_creating_rows(repository, profile, listing):
    sender = Sender()
    summary = run(repository, profile, sender, [listing, sibling(listing)], dry_run=True)
    assert sum(row.telegram_action == "WOULD_SEND" for row in summary.dry_run_results) == 1
    assert sum("suppressed_same_project_family" in row.telegram_reason
               for row in summary.dry_run_results) == 1
    with repository.session_factory() as session:
        assert session.scalars(select(ListingRecord)).all() == []
        assert session.scalars(select(NotificationOutboxRecord)).all() == []
    assert sender.messages == []


def test_audit_opens_database_read_only_and_never_sends(
    repository, listing, tmp_path, monkeypatch, capsys
):
    for observation in (listing, sibling(listing)):
        repository.upsert_observation(observation)
    path = tmp_path / "family.db"
    before = hashlib.sha256(path.read_bytes()).hexdigest()

    def forbidden(*args, **kwargs):
        pytest.fail("Audit attempted a Telegram send")

    monkeypatch.setattr(TelegramClient, "send_message", forbidden)
    assert audit_main(["--database", str(path), "--days", "30"]) == 0
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before
    assert "families=1 listings=2 before=2 after=1 suppressed=1" in capsys.readouterr().out
