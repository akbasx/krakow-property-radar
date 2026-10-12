"""Offline recommendation policy, delivery, and historical inventory tests."""

import base64
from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

from app.config_loader import load_search_profile
from app.database import ListingRepository, create_database_engine, initialize_database
from app.database.models import RecommendationRecord
from app.models.property_listing import PropertyCondition, PropertyType
from app.monitoring.backfill import backfill
from app.monitoring.top_picks import format_candidates, select_daily_balanced
from app.recommendations.formatter import format_recommendation
from app.recommendations.service import (
    RecommendationCategory,
    RecommendationService,
    RecommendationSettings,
)
from app.scoring import (
    DEFAULT_SHORTLIST_THRESHOLD,
    OpportunityScore,
    OpportunityTier,
    tier_for_score,
)
from app.sources import MockSourceAdapter


@pytest.fixture
def components(tmp_path):
    engine = create_database_engine(f"sqlite:///{tmp_path / 'inventory.db'}")
    initialize_database(engine)
    repository = ListingRepository(sessionmaker(engine, expire_on_commit=False))
    profile = load_search_profile("config/search_profile.yaml")
    service = RecommendationService(repository, profile)
    yield repository, service
    engine.dispose()


def listing(**changes):
    original = MockSourceAdapter().fetch_listings()[0]
    values = original.model_dump(exclude={"price_per_m2_pln"})
    values.update(price_pln=550_000, area_m2=110.0, has_terrace=True)
    values.update(changes)
    return type(original).model_validate(values)


def test_ranking_recency_rejection_and_limit(components):
    repository, service = components
    now = datetime.now(UTC)
    for identity, changes, age in [
        ("best", {}, 0), ("tie", {}, 0),
        ("normal", {"price_pln": 900_000, "area_m2": 60.0}, 0),
        ("reject", {"has_parking": False}, 0), ("stale", {}, 31),
    ]:
        repository.upsert_observation(
            listing(source_listing_id=identity, **changes),
            observed_at=now - timedelta(days=age),
        )
    candidates = service.candidates(now=now)
    assert [c.listing.source_listing_id for c in candidates] == ["best", "tie", "normal"]
    assert len(service.candidates(limit=1, now=now)) == 1
    assert candidates[0].category is RecommendationCategory.ABSOLUTE
    assert candidates[1].category is RecommendationCategory.ABSOLUTE
    assert candidates[2].category is RecommendationCategory.BEST_AVAILABLE


def test_absolute_then_best_available_fill_and_floor(components):
    repository, service = components
    now = datetime.now(UTC)
    scores = {"absolute": 70, "relative": 30, "below": 29}
    for identity in scores:
        repository.upsert_observation(
            listing(
                source_listing_id=identity,
                district=identity,
                title=identity.title(),
            ),
            observed_at=now,
        )
    service.scorer = SimpleNamespace(
        score=lambda value, filtered: OpportunityScore(
            scores[value.source_listing_id],
            tier_for_score(scores[value.source_listing_id]),
            [f"Reason for {value.source_listing_id}"],
            [],
        )
    )

    candidates = service.candidates(
        limit=5, property_type=PropertyType.APARTMENT, now=now
    )

    assert [candidate.listing.source_listing_id for candidate in candidates] == [
        "absolute",
        "relative",
    ]
    assert [candidate.category for candidate in candidates] == [
        RecommendationCategory.ABSOLUTE,
        RecommendationCategory.BEST_AVAILABLE,
    ]
    assert candidates[1].opportunity.tier is OpportunityTier.NORMAL
    assert candidates[1].inventory_rank == 2
    assert candidates[1].inventory_total == 3
    assert DEFAULT_SHORTLIST_THRESHOLD == 65


def test_buyer_top_picks_return_fewer_than_quota_when_rest_are_low_priority(components):
    repository, service = components
    now = datetime.now(UTC)
    for identity, changes in (
        ("worth", {"condition": PropertyCondition.MODERN}),
        ("low", {"condition": PropertyCondition.NEEDS_RENOVATION}),
    ):
        repository.upsert_observation(
            listing(
                source_listing_id=identity,
                has_parking=True,
                construction_year=2020,
                price_pln=890_000 if identity == "low" else 550_000,
                area_m2=61 if identity == "low" else 110,
                city="Włosań" if identity == "low" else "Kraków",
                has_terrace=False if identity == "low" else True,
                **changes,
            ),
            observed_at=now,
        )
    scores = {"worth": 60, "low": 42}
    service.scorer = SimpleNamespace(
        score=lambda value, filtered: OpportunityScore(
            scores[value.source_listing_id],
            tier_for_score(scores[value.source_listing_id]),
            ["Verified profile evidence"],
            [],
        )
    )

    candidates = service.buyer_candidates(limit=5, now=now)

    assert [candidate.listing.source_listing_id for candidate in candidates] == ["worth"]
    assert candidates[0].buyer_assessment.recommendation_class.value == "STRONG_CANDIDATE"


def test_buyer_ranking_report_includes_low_priority_candidates(components):
    repository, service = components
    now = datetime.now(UTC)
    repository.upsert_observation(
        listing(
            source_listing_id="low",
            title="Domek do adaptacji",
            city="Janowice",
            district=None,
            price_pln=520_000,
            area_m2=100.0,
            rooms=2,
            has_parking=None,
            construction_year=None,
        ),
        observed_at=now,
    )

    candidates = service.buyer_ranking_candidates(limit=5, now=now)

    assert candidates[0].buyer_assessment.recommendation_class.value == "LOW_PRIORITY"


def test_best_available_delivery_is_deduplicated_and_formatted(components):
    repository, service = components
    now = datetime.now(UTC)
    value = listing(source_listing_id="relative", district="Ruczaj")
    repository.upsert_observation(value, observed_at=now)
    service.scorer = SimpleNamespace(
        score=lambda value, filtered: OpportunityScore(
            42,
            OpportunityTier.NORMAL,
            ["Factual reason"],
            ["Parking information unknown"],
        )
    )
    candidate = service.candidates(now=now)[0]

    text = format_recommendation(candidate)
    assert "WORTH REVIEWING" in text
    assert "WHY IT FITS" in text
    assert "CHECK" in text
    assert "Best available" not in text
    assert "ranked #" not in text
    assert "#1 of 1" not in text
    assert "recently seen" not in text
    assert candidate.category is RecommendationCategory.BEST_AVAILABLE
    assert (candidate.inventory_rank, candidate.inventory_total) == (1, 1)
    assert f'href="{value.url}"' in text
    assert "MARKET" in text
    assert "Known-inventory comparison only; not a valuation." in text
    messages = []
    service.send([candidate], SimpleNamespace(
        send_message=lambda text, **kwargs: messages.append(text)
    ))
    assert len(messages) == 1
    assert service.candidates(now=now) == []
    with repository.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(RecommendationRecord)) == 1


def test_recommendation_message_has_compact_buyer_explanation(components):
    repository, service = components
    value = listing(
        source_listing_id="buyer-message",
        has_parking=True,
        construction_year=2020,
        condition=PropertyCondition.MODERN,
    )
    repository.upsert_observation(value)
    service.scorer = SimpleNamespace(
        score=lambda listing, filtered: OpportunityScore(
            70,
            OpportunityTier.WORTH_REVIEWING,
            ["Parking confirmed", "Preferred Kraków area"],
            [],
        )
    )

    candidate = service.buyer_candidates()[0]
    text = format_recommendation(candidate)

    assert "WHY IT FITS" in text
    assert "STRONG CANDIDATE" in text
    assert "Personal fit" not in text


def test_rank_presentation_removal_preserves_candidate_data_and_sections(components):
    repository, service = components
    for identity, district in (("first", "Ruczaj"), ("second", "Swoszowice")):
        repository.upsert_observation(listing(source_listing_id=identity, district=district))
    candidates = service.candidates()
    snapshot = deepcopy(candidates)
    output = format_candidates(candidates)
    row_ids = [
        int(line.split(" | ")[0])
        for line in output.splitlines() if line.split(" | ")[0].isdigit()
    ]
    assert row_ids == [candidate.database_id for candidate in candidates]
    for candidate in candidates:
        assessment = replace(candidate.buyer_assessment, cautions=["Verify availability"])
        opportunity = replace(candidate.opportunity, cautions=["Review finishing costs"])
        absolute = replace(
            candidate, category=RecommendationCategory.ABSOLUTE,
            buyer_assessment=assessment, opportunity=opportunity,
        )
        relative = replace(absolute, category=RecommendationCategory.BEST_AVAILABLE)
        text = format_recommendation(relative)
        # Only the removed endorsement distinguished these presentations.
        assert text == format_recommendation(absolute)
        assert f"{assessment.ranking_score}/100" in text
        assert "WHY IT FITS" in text
        assert "CHECK" in text
        assert "Verify availability" in text
        assert "Review finishing costs" in text
        assert "Best available" not in text
        assert "ranked #" not in text
        assert f"#{candidate.inventory_rank} of {candidate.inventory_total}" not in text
    assert candidates == snapshot
    assert service.candidates() == snapshot


def test_removed_rank_line_preserves_existing_visible_caution_limit(components):
    repository, service = components
    repository.upsert_observation(listing())
    candidate = service.candidates()[0]
    candidate = replace(
        candidate, category=RecommendationCategory.BEST_AVAILABLE,
        buyer_assessment=replace(candidate.buyer_assessment, cautions=[]),
        opportunity=replace(candidate.opportunity, cautions=[
            "First caution", "Second caution", "Third caution", "Fourth caution",
        ]),
    )
    text = format_recommendation(candidate)
    assert all(caution in text for caution in candidate.opportunity.cautions[:3])
    assert "Fourth caution" not in text


def test_possible_duplicates_remain_separate_inventory_candidates(components):
    repository, service = components
    now = datetime.now(UTC)
    for identity, title in (("first", "First title"), ("second", "Second title")):
        repository.upsert_observation(
            listing(source_listing_id=identity, title=title, district="Dębniki"),
            observed_at=now,
        )
    service.scorer = SimpleNamespace(
        score=lambda value, filtered: OpportunityScore(
            41, OpportunityTier.NORMAL, [], []
        )
    )

    candidates = service.candidates(now=now)

    assert len(repository.list_listings()) == 2
    assert len(candidates) == 2
    assert [candidate.listing.source_listing_id for candidate in candidates] == [
        "first",
        "second",
    ]


def test_possible_duplicate_guard_suppresses_only_presentation_candidate(components):
    repository, service = components
    now = datetime.now(UTC)
    shared = {
        "price_pln": 859_000,
        "area_m2": 86.54,
        "rooms": 5,
        "floor": None,
    }
    repository.upsert_observation(
        listing(
            source="a_portal",
            source_listing_id="possible-a",
            district="BieÅ¼anÃ³w-Prokocim",
            has_parking=None,
            construction_year=None,
            **shared,
        ),
        observed_at=now,
    )
    repository.upsert_observation(
        listing(
            source="z_portal",
            source_listing_id="possible-b",
            district=None,
            has_parking=True,
            has_garden=True,
            construction_year=2026,
            **shared,
        ),
        observed_at=now,
    )
    repository.upsert_observation(
        listing(
            source="otodom",
            source_listing_id="distinct",
            district="DÄ™bniki",
            price_pln=700_000,
            area_m2=75,
            rooms=3,
        ),
        observed_at=now,
    )
    service.scorer = SimpleNamespace(
        score=lambda value, filtered: OpportunityScore(
            50, OpportunityTier.NORMAL, [], []
        )
    )

    candidates = service.candidates(limit=3, now=now)

    identities = [item.listing.source_listing_id for item in candidates]
    assert len({"possible-a", "possible-b"} & set(identities)) == 1
    assert "distinct" in identities
    possible_candidate = next(
        item for item in candidates if item.listing.source_listing_id.startswith("possible")
    )
    assert possible_candidate.possible_duplicate_ids


def test_same_price_unrelated_locations_are_not_near_duplicates(components):
    repository, service = components
    now = datetime.now(UTC)
    for identity, description in (("first", "Tyniec"), ("second", "Skotniki")):
        repository.upsert_observation(
            listing(
                source_listing_id=identity,
                district="Dębniki",
                description=description,
            ),
            observed_at=now,
        )
    service.scorer = SimpleNamespace(
        score=lambda value, filtered: OpportunityScore(
            41, OpportunityTier.NORMAL, [], []
        )
    )

    assert len(service.candidates(now=now)) == 2


def test_property_type_filter_is_applied_before_selection(components):
    repository, service = components
    now = datetime.now(UTC)
    repository.upsert_observation(
        listing(source_listing_id="apartment", property_type=PropertyType.APARTMENT),
        observed_at=now,
    )
    repository.upsert_observation(
        listing(
            source_listing_id="house",
            property_type=PropertyType.HOUSE,
            district="Swoszowice",
        ),
        observed_at=now,
    )

    apartments = service.candidates(
        property_type=PropertyType.APARTMENT, now=now
    )
    houses = service.candidates(property_type=PropertyType.HOUSE, now=now)

    assert {item.listing.property_type for item in apartments} == {
        PropertyType.APARTMENT
    }
    assert {item.listing.property_type for item in houses} == {PropertyType.HOUSE}


def test_daily_balanced_caps_groups_without_cross_filling():
    calls = []

    class Service:
        def buyer_candidates(self, *, limit, min_score, property_type):
            calls.append((limit, min_score, property_type))
            available = 1 if property_type is PropertyType.APARTMENT else 8
            return [f"{property_type.value}-{index}" for index in range(min(limit, available))]

    apartments, houses = select_daily_balanced(
        Service(), apartments=3, houses=3
    )

    assert apartments == ["apartment-0"]
    assert houses == ["house-0", "house-1", "house-2"]
    assert len(apartments + houses) == 4
    assert calls == [
        (3, 65, PropertyType.APARTMENT),
        (3, 65, PropertyType.HOUSE),
    ]


def test_daily_balanced_selects_at_most_six():
    class Service:
        def buyer_candidates(self, *, limit, min_score, property_type):
            return [f"{property_type.value}-{index}" for index in range(limit)]

    apartments, houses = select_daily_balanced(
        Service(), apartments=3, houses=3
    )

    assert len(apartments) == 3
    assert len(houses) == 3
    assert len(apartments + houses) == 6


@pytest.mark.parametrize("property_type", list(PropertyType))
def test_possible_duplicates_remain_separate_per_type(
    components, property_type
):
    repository, service = components
    now = datetime.now(UTC)
    for identity in ("first", "second"):
        repository.upsert_observation(
            listing(source_listing_id=identity, property_type=property_type),
            observed_at=now,
        )
    service.scorer = SimpleNamespace(
        score=lambda value, filtered: OpportunityScore(
            41, OpportunityTier.NORMAL, [], []
        )
    )

    candidates = service.candidates(property_type=property_type, now=now)

    assert len(candidates) == 2
    assert len(repository.list_listings()) == 2


def test_apartment_and_house_do_not_suppress_each_other(components):
    repository, service = components
    now = datetime.now(UTC)
    for property_type in PropertyType:
        repository.upsert_observation(
            listing(
                source_listing_id=property_type.value,
                property_type=property_type,
            ),
            observed_at=now,
        )
    service.scorer = SimpleNamespace(
        score=lambda value, filtered: OpportunityScore(
            41, OpportunityTier.NORMAL, [], []
        )
    )

    assert len(service.candidates(now=now)) == 2


@pytest.mark.parametrize("property_type", list(PropertyType))
def test_delivered_candidate_advances_within_same_property_type(
    components, property_type
):
    repository, service = components
    now = datetime.now(UTC)
    for identity, district in (("first", "Dębniki"), ("second", "Ruczaj")):
        repository.upsert_observation(
            listing(
                source_listing_id=identity,
                property_type=property_type,
                district=district,
                description=district,
            ),
            observed_at=now,
        )
    first = service.candidates(
        limit=1, property_type=property_type, now=now
    )[0]
    service.record_delivery(
        first.listing,
        first.opportunity,
        category=first.category,
        now=now,
    )

    remaining = service.candidates(
        limit=1, property_type=property_type, now=now
    )

    assert len(remaining) == 1
    assert remaining[0].listing.source_listing_id != first.listing.source_listing_id


@pytest.mark.parametrize("change", ["price", "score", "tier", "feature", "cooldown", "small"])
def test_resend_policy(components, change):
    repository, service = components
    now = datetime.now(UTC)
    value = listing()
    repository.upsert_observation(value, observed_at=now)
    candidate = service.candidates(now=now)[0]
    prior = SimpleNamespace(
        price_pln=value.price_pln, score=candidate.opportunity.score,
        features='["has_parking", "has_garden", "has_terrace"]', recommended_at=now,
    )
    if change == "price":
        prior.price_pln += 1
    elif change == "score":
        prior.score -= 10
    elif change == "tier":
        prior.score = 79
    elif change == "feature":
        prior.features = '[]'
    elif change == "cooldown":
        prior.recommended_at -= timedelta(days=14)
    else:
        prior.score -= 1
    assert service.improved(candidate, prior, now) is (change != "small")


def test_success_records_delivery_failure_does_not(components):
    repository, service = components
    repository.upsert_observation(listing())
    candidates = service.candidates()

    class Sender:
        def send_message(self, message, *, reply_markup=None):
            raise RuntimeError("offline failure")

    with pytest.raises(RuntimeError):
        service.send(candidates, Sender())
    assert len(service.candidates()) == 1
    messages = []
    service.send(candidates, SimpleNamespace(
        send_message=lambda text, **kwargs: messages.append(text)
    ))
    assert len(messages) == 1
    assert service.candidates() == []
    with repository.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(RecommendationRecord)) == 1


def test_cached_translation_preview_and_outside_caution(components):
    repository, service = components
    value = listing(
        city="Wieliczka", price_pln=100_000, area_m2=200.0, condition=PropertyCondition.MODERN
    )
    repository.upsert_observation(value)
    repository.save_title_translation(value.source, value.source_listing_id,
                                      value.title, "Ev <bahçe>")
    service.scorer = SimpleNamespace(
        score=lambda value, filtered: OpportunityScore(
            42,
            OpportunityTier.NORMAL,
            ["Useful factual property detail"],
            ["Outside Kraków — value advantage not yet verified"],
        )
    )
    candidate = service.candidates()[0]
    text = format_recommendation(candidate)
    assert "🇹🇷 Ev &lt;bahçe&gt;" in text
    assert "Outside Kraków" in text
    assert "STRONG CANDIDATE" in text
    assert candidate.category is RecommendationCategory.BEST_AVAILABLE


def test_best_available_floor_loads_from_environment(monkeypatch):
    monkeypatch.setenv("TOP_PICKS_BEST_AVAILABLE_MIN_SCORE", "37")

    assert RecommendationSettings.from_environment().best_available_min_score == 37


def message(identity, day, price):
    html = f'''<div><h2>Valid email listing</h2><p>Kraków, małopolskie</p>
    <span>{price} zł</span><span>70,00 m²</span><span>2 pokoje</span>
    <a href="https://clicks.alerts.otodom.pl/x">Zobacz ogłoszenie</a></div>'''
    return {"id": identity, "payload": {"mimeType": "text/html", "headers": [
        {"name": "From", "value": "zapisane-wyszukiwania@alerts.otodom.pl"},
        {"name": "Subject", "value": "Kraków +15km, mieszkania na sprzedaż"},
        {"name": "Date", "value": f"{day} Sep 2025 12:00:00 +0000"},
    ], "body": {"data": base64.urlsafe_b64encode(html.encode()).decode()}}}


def test_backfill_chronological_idempotent_no_notifications(components):
    repository, service = components
    messages = {"new": message("new", 3, "750 000"),
                "old": message("old", 1, "800 000"),
                "duplicate": message("duplicate", 2, "800 000"),
                "unrelated": {"id": "unrelated", "internalDate": "1756728000000"}}
    client = SimpleNamespace(iter_message_ids=lambda query: iter(messages),
                             fetch_message=messages.__getitem__)
    counts = backfill(client, repository, service.filter)
    assert counts["messages_scanned"] == 4
    assert counts["parsed"] == 3
    assert counts["ignored"] == 1
    rows = repository.list_listings()
    assert len(rows) == 1
    assert rows[0].price_pln == 750_000
    assert len(repository.get_price_history(rows[0].source, rows[0].source_listing_id)) == 1
    backfill(client, repository, service.filter)
    assert len(repository.list_listings()) == 1
    assert len(repository.get_price_history(rows[0].source, rows[0].source_listing_id)) == 1
    assert service.candidates() == []  # Old mail was not refreshed to today's date.
    with repository.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(RecommendationRecord)) == 0


def test_gmail_pagination():
    from app.gmail.client import GmailClient

    calls = []

    class API:
        def users(self):
            return self

        def messages(self):
            return self

        def list(self, **kwargs):
            calls.append(kwargs)
            return self

        def execute(self):
            if len(calls) == 1:
                return {"messages": [{"id": "one"}], "nextPageToken": "next"}
            return {"messages": [{"id": "one"}, {"id": "two"}]}

    assert list(GmailClient(API()).iter_message_ids("query")) == ["one", "two"]
    assert calls[1]["pageToken"] == "next"


def test_translation_only_on_send_and_failure_falls_back(components):
    from app.translation.service import TitleTranslationService

    repository, service = components
    value = listing()
    repository.upsert_observation(value)
    calls = []

    class Provider:
        def translate(self, text, **kwargs):
            calls.append(text)
            raise RuntimeError("unavailable")

    translation = TitleTranslationService(repository, Provider())
    candidates = service.candidates()
    format_recommendation(candidates[0])
    assert calls == []
    messages = []
    service.send(candidates, SimpleNamespace(
        send_message=lambda text, **kwargs: messages.append(text)
    ),
                 translation=translation)
    assert calls == [value.title]
    assert "🇵🇱" in messages[0]
    assert "🇹🇷" not in messages[0]


def test_normal_new_alert_marks_recommendation(components):
    from app.gmail.ingestion import ParsedEmailResult
    from app.monitoring.gmail_runner import run_gmail_batch
    from app.telegram.service import TelegramNotificationService

    repository, service = components
    value = listing(condition=PropertyCondition.MODERN)
    provider = SimpleNamespace(fetch_email_results=lambda: [ParsedEmailResult(
        "message", "FakeParser", [value]
    )])
    messages = []

    class Sender:
        def send_message(self, text, *, reply_markup=None):
            messages.append(text)

    summary = run_gmail_batch(
        provider, service.filter, repository,
        TelegramNotificationService(Sender()),
        dry_run=False,
    )
    assert summary.telegram_sent == 1
    assert len(messages) == 1
    assert service.candidates() == []


def test_preview_cli_is_read_only(components, monkeypatch, capsys, tmp_path):
    from app.monitoring import top_picks

    repository, service = components
    repository.upsert_observation(listing())
    monkeypatch.setattr(top_picks.Path, "is_file", lambda self: True)
    monkeypatch.setattr(top_picks, "create_database_engine",
                        lambda *args: repository.session_factory.kw["bind"])
    assert top_picks.main(["--limit", "1"]) == 0
    output = capsys.readouterr().out
    assert "DB ID | Personal | Buyer score | Confidence" in output
    assert "Rank |" not in output
    assert len(service.candidates()) == 1


def test_daily_balanced_preview_has_two_sections_and_does_not_send(
    components, monkeypatch, capsys
):
    from app.monitoring import top_picks

    repository, _ = components
    repository.upsert_observation(
        listing(source_listing_id="apartment", property_type=PropertyType.APARTMENT)
    )
    repository.upsert_observation(
        listing(
            source_listing_id="house",
            property_type=PropertyType.HOUSE,
            district="Swoszowice",
        )
    )
    monkeypatch.setattr(top_picks.Path, "is_file", lambda self: True)
    monkeypatch.setattr(
        top_picks,
        "create_database_engine",
        lambda *args: repository.session_factory.kw["bind"],
    )
    monkeypatch.setattr(
        top_picks,
        "deliver_candidates",
        lambda *args: pytest.fail("Preview attempted Telegram delivery"),
    )

    assert top_picks.main(
        ["--daily-balanced", "--apartments", "3", "--houses", "3"]
    ) == 0

    output = capsys.readouterr().out
    assert "=== APARTMENTS ===" in output
    assert "=== HOUSES ===" in output
    assert "Apartments selected: 1" in output
    assert "Houses selected: 1" in output
    assert "Total selected: 2" in output


def test_daily_balanced_send_flag_uses_existing_delivery_path(
    components, monkeypatch, capsys
):
    from app.monitoring import top_picks

    repository, _ = components
    repository.upsert_observation(
        listing(source_listing_id="apartment", property_type=PropertyType.APARTMENT)
    )
    repository.upsert_observation(
        listing(
            source_listing_id="house",
            property_type=PropertyType.HOUSE,
            district="Swoszowice",
        )
    )
    delivered = []
    monkeypatch.setenv("PROPERTY_RADAR_EXTERNAL_DELIVERY_LOCK", "daily_top_picks")
    monkeypatch.setattr(top_picks.Path, "is_file", lambda self: True)
    monkeypatch.setattr(
        top_picks,
        "create_database_engine",
        lambda *args: repository.session_factory.kw["bind"],
    )
    monkeypatch.setattr(
        top_picks,
        "deliver_candidates",
        lambda service, repository, candidates: delivered.extend(candidates)
        or len(candidates),
    )

    assert top_picks.main(
        [
            "--daily-balanced",
            "--apartments",
            "3",
            "--houses",
            "3",
            "--send",
        ]
    ) == 0

    assert {candidate.listing.property_type for candidate in delivered} == {
        PropertyType.APARTMENT,
        PropertyType.HOUSE,
    }
    assert "Recommendations delivered: 2" in capsys.readouterr().out


def test_older_backfill_cannot_overwrite_newer_inventory(components):
    repository, service = components
    raw = message("old", 1, "800 000")
    from app.gmail.normalizer import normalize_gmail_message
    from app.gmail.parsers import default_email_parsers

    value = default_email_parsers()[0].parse(normalize_gmail_message(raw))[0]
    value = value.model_copy(update={"price_pln": 700_000})
    repository.upsert_observation(value)
    client = SimpleNamespace(iter_message_ids=lambda query: ["old"],
                             fetch_message=lambda identity: raw)
    backfill(client, repository, service.filter)
    assert repository.list_listings()[0].price_pln == 700_000
    assert repository.get_price_history(value.source, value.source_listing_id) == []
