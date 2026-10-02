"""Source labels are shared presentation, never persisted property identity."""

import hashlib
from copy import deepcopy
from unittest.mock import patch

import pytest
from sqlalchemy.orm import sessionmaker

from app.config_loader import load_search_profile
from app.database import ListingRepository, create_database_engine, initialize_database
from app.deduplication import compare_listings
from app.monitoring.top_picks import format_candidates
from app.recommendations.formatter import format_recommendation
from app.recommendations.service import RecommendationService
from app.sources import MockSourceAdapter
from app.telegram import TelegramClient, TelegramMessageFormatter, preview
from app.telegram.presentation import source_label


@pytest.mark.parametrize("source, expected", [
    ("otodom", "Otodom"), ("OTODOM", "Otodom"),
    ("olx", "OLX"), ("OLX", "OLX"),
    ("morizon", "Morizon"), ("gratka", "Gratka"),
    ("nieruchomosci_online", "Nieruchomosci Online"),
    ("nieruchomosci-online", "Nieruchomosci Online"),
    (" NIERUCHOMOSCI  Online ", "Nieruchomosci Online"),
    ("domiporta", "Domiporta"), ("mock", "Mock"),
    ("fixture_source", "Fixture Source"), ("", "Unknown"),
])
def test_readable_source_labels(source, expected):
    assert source_label(source) == expected


@pytest.mark.parametrize("source", [
    "otodom", "olx", "morizon", "gratka", "nieruchomosci_online", "fixture_source",
])
def test_all_listing_presentations_share_labels_without_changing_identity(
    tmp_path, monkeypatch, capsys, source,
):
    path = tmp_path / "inventory.db"
    engine = create_database_engine(f"sqlite:///{path}")
    initialize_database(engine)
    repository = ListingRepository(sessionmaker(engine, expire_on_commit=False))
    listing = MockSourceAdapter().fetch_listings()[0].model_copy(update={
        "source": source, "source_listing_id": "original-listing-id",
        "construction_year": 2026,
    })
    repository.upsert_observation(listing)
    service = RecommendationService(repository, load_search_profile("config/search_profile.yaml"))
    candidate = service.buyer_ranking_candidates(limit=1)[0]
    result = preview._preview_result(repository, listing)
    original = deepcopy(candidate)
    original_result = deepcopy(result)
    duplicate_before = compare_listings(listing, listing)
    before = hashlib.sha256(path.read_bytes()).hexdigest()

    def forbidden(*args, **kwargs):
        pytest.fail("Source-label preview attempted a Telegram send")

    monkeypatch.setattr(TelegramClient, "send_message", forbidden)
    expected = source_label(source)
    formatter = TelegramMessageFormatter()
    text = formatter.format(result)
    with patch(
        "app.telegram.formatter.source_label", lambda value: value.replace("_", " ").title(),
    ):
        legacy = formatter.format(result)
    assert text == legacy.rsplit("Source: ", 1)[0] + f"Source: {expected}"
    recommendation = format_recommendation(candidate)
    with patch("app.recommendations.formatter.source_label", lambda value: value.title()):
        legacy = format_recommendation(candidate)
    assert recommendation == legacy.rsplit("Source: ", 1)[0] + f"Source: {expected}"
    shortlist = format_candidates([candidate])
    with patch("app.monitoring.top_picks.source_label", lambda value: value):
        legacy = format_candidates([candidate])
    assert shortlist == legacy.replace(f" | {source} | ", f" | {expected} | ")
    assert preview._render_persisted_test_message(repository, listing).endswith(
        f"Source: {expected}"
    )
    monkeypatch.setattr(preview, "_DATABASE_PATH", path)
    preview.main(["--persisted", "--listing-id", "1"])
    assert f"Source: {expected}" in capsys.readouterr().out
    assert candidate == original
    assert result == original_result
    assert compare_listings(listing, listing) == duplicate_before
    stored = repository.list_listings()[0]
    assert stored.source == source
    assert stored.source_listing_id == "original-listing-id"
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before
    engine.dispose()


def test_unrecognized_source_is_html_escaped_at_render_boundary():
    listing = MockSourceAdapter().fetch_listings()[0].model_copy(update={
        "source": "custom_<portal>&",
    })
    result = preview._monitoring_result(listing)
    text = TelegramMessageFormatter().format(result)
    assert "Source: Custom &lt;Portal&gt;&amp;" in text
    assert listing.source == "custom_<portal>&"
