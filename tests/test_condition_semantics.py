"""Developer finish stays unfinished through local parsing, manual facts and previews."""

import hashlib
from dataclasses import asdict
from datetime import UTC, datetime

import pytest
from sqlalchemy.orm import sessionmaker

from app.config_loader import load_search_profile
from app.database import ListingRepository, create_database_engine, initialize_database
from app.database.conversion import record_to_listing
from app.database.models import ListingRecord
from app.enrichment_proposal import Confidence, propose
from app.gmail.models import NormalizedEmail
from app.gmail.parsers.otodom import OtodomEmailParser
from app.manual_enrichment import effective_listing, save_manual_facts
from app.models.property_listing import MarketType, PropertyCondition
from app.monitoring.manual_enrichment import _render
from app.monitoring.top_picks import format_candidates
from app.normalize import classify_property_condition, effective_property_condition
from app.recommendations.formatter import format_recommendation
from app.recommendations.service import RecommendationService
from app.sources import MockSourceAdapter
from app.telegram import TelegramClient, TelegramMessageFormatter, preview
from app.telegram.presentation import condition_label


@pytest.mark.parametrize("text, condition", [
    ("stan deweloperski", "developer_standard"),
    ("w stanie deweloperskim", "developer_standard"),
    ("stan developerski", "developer_standard"),
    ("nowe mieszkanie do wykończenia", "developer_standard"),
    ("Mieszkanie, rynek pierwotny, do wykończenia", "developer_standard"),
    ("po generalnym remoncie", "fully_renovated"),
    ("gotowe do zamieszkania", "fully_renovated"),
    ("do remontu", "needs_renovation"),
    ("do generalnego remontu", "needs_renovation"),
    ("Rynek pierwotny. Rok budowy: 2026", "unknown"),
    ("Nowe budownictwo", "unknown"),
    ("Nowe mieszkanie", "unknown"),
    ("Kuchnia do wykończenia", "unknown"),
])
def test_shared_classification_and_local_proposals_agree(tmp_path, text, condition):
    assert classify_property_condition(text).value == condition
    file = tmp_path / "listing.txt"
    file.write_text("Stan mieszkania: brak informacji\n" + text, encoding="utf-8")
    fact = propose(1, file).facts["condition"]
    assert fact.value == (None if condition == "unknown" else condition)
    if fact.value:
        assert fact.confidence is Confidence.HIGH


def test_authorized_email_fixture_does_not_promote_developer_finish_to_new():
    email = NormalizedEmail(
        "fixture", None, "Kraków mieszkania na sprzedaż",
        "zapisane-wyszukiwania@alerts.otodom.pl", None, datetime.now(UTC), None,
        '<div><h2>Mieszkanie w stanie deweloperskim</h2>'
        '<p>Kraków, małopolskie</p><span>700 000 zł</span>'
        '<span>70,00 m²</span><span>3 pokoje</span>'
        '<a href="https://www.otodom.pl/pl/oferta/lokal-IDabc123">Zobacz ogłoszenie</a>'
        '</div>', None,
    )
    listings = OtodomEmailParser().parse(email)
    assert len(listings) == 1
    assert listings[0].condition is PropertyCondition.DEVELOPER_STANDARD
    assert listings[0].title == "Mieszkanie w stanie deweloperskim"


@pytest.mark.parametrize("condition", [None, PropertyCondition.UNKNOWN, PropertyCondition.NEW])
def test_explicit_developer_standard_precedence_is_not_changed(condition):
    result = effective_property_condition(
        explicit=condition, title="Mieszkanie w stanie deweloperskim",
    )
    assert result is (PropertyCondition.NEW if condition is PropertyCondition.NEW
                      else PropertyCondition.DEVELOPER_STANDARD)


@pytest.mark.parametrize("condition, label", [
    (PropertyCondition.DEVELOPER_STANDARD, "Developer standard (interior finishing required)"),
    (PropertyCondition.FULLY_RENOVATED, "Renovated / move-in ready"),
    (PropertyCondition.NEEDS_RENOVATION, "Needs renovation"),
    (PropertyCondition.NEW, "New (interior finish unverified)"),
    (PropertyCondition.MODERN, "Modern"),
    (PropertyCondition.UNKNOWN, "Unknown"), (None, "Unknown"),
])
def test_shared_display_labels(condition, label):
    assert condition_label(condition) == label


def test_manual_developer_standard_is_effective_and_all_previews_share_label(
    tmp_path, monkeypatch, capsys,
):
    path = tmp_path / "inventory.db"
    engine = create_database_engine(f"sqlite:///{path}")
    initialize_database(engine)
    repository = ListingRepository(sessionmaker(engine, expire_on_commit=False))
    listing = MockSourceAdapter().fetch_listings()[0].model_copy(update={
        "title": "Nowe mieszkanie", "condition": None, "construction_year": 2026,
        "market_type": MarketType.PRIMARY,
    })
    repository.upsert_observation(listing)
    with repository.session_factory.begin() as session:
        save_manual_facts(session, 1, {"condition": "developer_standard"}, allow_overwrite=True)
    with repository.session_factory() as session:
        record = session.get(ListingRecord, 1)
        effective = effective_listing(session, record, record_to_listing(record))
        assert record.condition is None
    assert effective.condition is PropertyCondition.DEVELOPER_STANDARD
    assert effective.construction_year == 2026
    assert effective.market_type is MarketType.PRIMARY
    service = RecommendationService(repository, load_search_profile("config/search_profile.yaml"))
    candidate = service.buyer_ranking_candidates(limit=1)[0]
    before_assessment = asdict(candidate.buyer_assessment)
    before_opportunity = asdict(candidate.opportunity)
    before_file = hashlib.sha256(path.read_bytes()).hexdigest()

    def forbidden(*args, **kwargs):
        pytest.fail("Condition preview attempted Telegram delivery")

    monkeypatch.setattr(TelegramClient, "send_message", forbidden)
    result = preview._preview_result(repository, effective)
    label = condition_label(effective.condition)
    for text in (
        TelegramMessageFormatter().format(result), format_recommendation(candidate),
        preview._render_persisted_test_message(repository, effective),
        format_candidates([candidate]),
    ):
        assert label in text
        assert "Renovated" not in text
        assert "Move-in ready" not in text
        assert "Condition confirmed: new" not in text
    monkeypatch.setattr(preview, "_DATABASE_PATH", path)
    preview.main(["--persisted", "--listing-id", "1"])
    assert label in capsys.readouterr().out
    assert asdict(candidate.buyer_assessment) == before_assessment
    assert asdict(candidate.opportunity) == before_opportunity
    assert service.buyer_ranking_candidates(limit=1)[0] == candidate
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before_file
    engine.dispose()


def test_manual_condition_conflicts_remain_visible():
    from types import SimpleNamespace

    source = SimpleNamespace(
        id=1, has_parking=True, construction_year=2026, street=None,
        condition=PropertyCondition.FULLY_RENOVATED, floor=0,
        has_balcony=None, has_terrace=None, has_garden=None,
    )
    manual = SimpleNamespace(
        parking_status=None, construction_year=None, address=None,
        condition="developer_standard", floor=None, elevator=None, balcony=None,
        terrace=None, garden=None, garden_legal_status=None, notes=None,
    )
    assert "CONFLICTS\ncondition" in _render(source, manual)
