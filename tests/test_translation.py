"""Tests for optional cache-aware Polish-to-Turkish title enrichment."""

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.database import ListingRepository, create_database_engine, initialize_database
from app.database.models import ListingRecord
from app.events import detect_listing_event
from app.filters import FilterDecision, FilterResult
from app.models.property_listing import PropertyListing
from app.monitoring import MonitoringResult
from app.sources import MockSourceAdapter
from app.telegram import TelegramMessageFormatter, TelegramNotificationService
from app.translation import (
    TRANSLATION_NORMALIZATION_VERSION,
    TitleTranslationService,
    TranslationSettings,
    create_translation_provider,
    deterministic_glossary_title,
    protect_title,
    test_connection,
)


@pytest.fixture
def listing_factory() -> Callable[..., PropertyListing]:
    baseline = MockSourceAdapter().fetch_listings()[0]

    def create(**changes: Any) -> PropertyListing:
        data = baseline.model_dump(exclude={"price_per_m2_pln"})
        data.update(changes)
        return PropertyListing.model_validate(data)

    return create


@dataclass
class FakeProvider:
    result: str = "Bahçeli modern daire"
    calls: list[tuple[str, str, str]] = field(default_factory=list)
    error: Exception | None = None

    def translate(
        self, text: str, *, source_language: str = "PL", target_language: str = "TR"
    ) -> str:
        self.calls.append((text, source_language, target_language))
        if self.error is not None:
            raise self.error
        return self.result


@dataclass
class EchoProvider:
    """Provider double that returns protected text unchanged."""

    calls: list[tuple[str, str, str]] = field(default_factory=list)

    def translate(
        self, text: str, *, source_language: str = "PL", target_language: str = "TR"
    ) -> str:
        self.calls.append((text, source_language, target_language))
        return text


@dataclass
class FakeCache:
    values: dict[tuple[str, str, str], str] = field(default_factory=dict)

    def get_title_translation(
        self, source: str, source_listing_id: str, original_title: str
    ) -> str | None:
        return self.values.get((source, source_listing_id, original_title))

    def save_title_translation(
        self,
        source: str,
        source_listing_id: str,
        original_title: str,
        translated_title_tr: str,
    ) -> None:
        self.values[(source, source_listing_id, original_title)] = translated_title_tr


@dataclass
class FakeSender:
    messages: list[str] = field(default_factory=list)

    def send_message(self, text: str) -> None:
        self.messages.append(text)


def result(
    listing: PropertyListing,
    *,
    decision: FilterDecision = FilterDecision.MATCH,
    previous: PropertyListing | None = None,
) -> MonitoringResult:
    return MonitoringResult(
        listing,
        FilterResult(decision, listing, []),
        detect_listing_event(listing, previous),
        False,
        None,
    )


def test_original_and_translated_titles_render_separately_and_escape_html(
    listing_factory: Callable[..., PropertyListing],
) -> None:
    listing = listing_factory(title="Dom <premium> & ogród")
    monitoring = result(listing)
    monitoring = replace(monitoring, translated_title_tr="Premium <ev> & bahçe")

    message = TelegramMessageFormatter().format(monitoring)

    assert "🇵🇱 Dom &lt;premium&gt; &amp; ogród" in message
    assert "🇹🇷 Premium &lt;ev&gt; &amp; bahçe" in message
    assert listing.title == "Dom <premium> & ogród"


def test_polish_title_is_shown_alone_when_translation_unavailable(
    listing_factory: Callable[..., PropertyListing],
) -> None:
    message = TelegramMessageFormatter().format(result(listing_factory(title="Polski dom")))
    assert "🇵🇱 Polski dom" in message
    assert "🇹🇷" not in message


def test_cache_prevents_repeat_and_changed_title_retranslates(
    listing_factory: Callable[..., PropertyListing],
) -> None:
    cache = FakeCache()
    provider = FakeProvider()
    service = TitleTranslationService(cache, provider)
    listing = listing_factory(title="Pierwszy tytuł")

    assert service.get_or_translate(listing) == "Bahçeli modern daire"
    assert service.get_or_translate(listing) == "Bahçeli modern daire"
    changed = listing.model_copy(update={"title": "Nowy tytuł"})
    assert service.get_or_translate(changed) == "Bahçeli modern daire"
    assert [call[0] for call in provider.calls] == ["Pierwszy tytuł", "Nowy tytuł"]


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("1 MP", "1 park yeri"),
        ("2 mp", "2 park yeri"),
        ("2 M.P.", "2 park yeri"),
        ("MP", "park yeri"),
        ("3 miejsca postojowe", "3 park yeri"),
        ("garaż podziemny", "yer altı garajı"),
        ("bez PCC", "PCC vergisi yok"),
        ("0 % prowizji", "komisyonsuz"),
        ("poddasze do adaptacji", "dönüşüme uygun çatı katı"),
        ("stan deweloperski", "geliştirici teslim durumu"),
        ("stan surowy zamknięty", "kapalı kaba inşaat"),
        ("stan surowy otwarty", "açık kaba inşaat"),
        ("stan surowy", "kaba inşaat"),
        ("do adaptacji", "uyarlama gerekli"),
        ("do remontu", "tadilat gerekli"),
        ("po remoncie", "yenilenmiş"),
        ("komórka lokatorska", "depo alanı"),
    ],
)
def test_real_estate_glossary_terms(source: str, expected: str) -> None:
    assert deterministic_glossary_title(source) == expected


def test_glossary_protects_critical_title_during_provider_translation(
    listing_factory: Callable[..., PropertyListing],
) -> None:
    title = "Dwupoziomowe | Z ogrodem | 2 km od Krakowa | 2 MP"
    provider = EchoProvider()

    translated = TitleTranslationService(FakeCache(), provider).get_or_translate(
        listing_factory(title=title)
    )

    assert translated == "Dubleks | Bahçeli | Krakow'a 2 km | 2 park yeri"
    assert "yatak odalı" not in translated
    assert "2 MP" not in provider.calls[0][0]
    assert provider.calls[0][0].count("__KPR_GLOSSARY_") == 4


def test_missing_provider_placeholder_falls_back_to_safe_glossary_output(
    listing_factory: Callable[..., PropertyListing],
) -> None:
    provider = FakeProvider(result="İki katlı | 2 yatak odalı")
    title = "Dwupoziomowe | 2 MP"

    translated = TitleTranslationService(FakeCache(), provider).get_or_translate(
        listing_factory(title=title)
    )

    assert translated == "Dubleks | 2 park yeri"
    assert "yatak odalı" not in translated


def test_glossary_preserves_numeric_property_facts() -> None:
    title = "230 m2 ogrodu | 5 pokoi | 12 min od Centrum"
    assert deterministic_glossary_title(title) == (
        "230 m² bahçe | 5 oda | Merkeze 12 dk"
    )


def test_placeholder_collision_does_not_replace_original_text() -> None:
    title = "__KPR_GLOSSARY_000__ | 1 MP"
    protected = protect_title(title)

    assert protected.text.startswith("__KPR_GLOSSARY_000__")
    assert deterministic_glossary_title(title) == "__KPR_GLOSSARY_000__ | 1 park yeri"


@pytest.mark.parametrize(
    ("decision", "previous_price"),
    [
        (FilterDecision.REJECT, None),
        (FilterDecision.MATCH, 800_000),
        (FilterDecision.MATCH, 700_000),
    ],
)
def test_reject_unchanged_and_price_increase_do_not_translate(
    listing_factory: Callable[..., PropertyListing],
    decision: FilterDecision,
    previous_price: int | None,
) -> None:
    listing = listing_factory(price_pln=800_000)
    previous = (
        listing_factory(price_pln=previous_price) if previous_price is not None else None
    )
    provider = FakeProvider()
    sender = FakeSender()
    service = TelegramNotificationService(
        sender,
        translation_service=TitleTranslationService(FakeCache(), provider),
    )

    notification = service.notify(result(listing, decision=decision, previous=previous))

    assert notification.sent is False
    assert provider.calls == []
    assert sender.messages == []


@pytest.mark.parametrize("previous_price", [None, 900_000])
def test_new_and_price_drop_translate_when_uncached(
    listing_factory: Callable[..., PropertyListing], previous_price: int | None
) -> None:
    listing = listing_factory(price_pln=800_000)
    previous = (
        listing_factory(price_pln=previous_price) if previous_price is not None else None
    )
    provider = FakeProvider()
    sender = FakeSender()
    service = TelegramNotificationService(
        sender,
        translation_service=TitleTranslationService(FakeCache(), provider),
    )

    notification = service.notify(result(listing, previous=previous))

    assert notification.sent is True
    assert len(provider.calls) == 1
    assert "🇹🇷 Bahçeli modern daire" in sender.messages[0]


def test_provider_failure_still_sends_polish_notification(
    listing_factory: Callable[..., PropertyListing], caplog: pytest.LogCaptureFixture
) -> None:
    provider = FakeProvider(error=RuntimeError("secret provider detail"))
    sender = FakeSender()
    service = TelegramNotificationService(
        sender,
        translation_service=TitleTranslationService(FakeCache(), provider),
    )

    notification = service.notify(result(listing_factory(title="Oryginalny tytuł")))

    assert notification.sent is True
    assert "🇵🇱 Oryginalny tytuł" in sender.messages[0]
    assert "🇹🇷" not in sender.messages[0]
    assert "secret provider detail" not in caplog.text


def test_no_configuration_disables_provider_and_keeps_polish(
    listing_factory: Callable[..., PropertyListing]
) -> None:
    settings = TranslationSettings.from_environment(
        environment={}, load_env_file=False
    )
    provider = create_translation_provider(settings)
    sender = FakeSender()
    service = TelegramNotificationService(
        sender,
        translation_service=TitleTranslationService(FakeCache(), provider),
    )

    service.notify(result(listing_factory(title="Tylko polski")))

    assert provider is None
    assert "🇵🇱 Tylko polski" in sender.messages[0]
    assert "🇹🇷" not in sender.messages[0]


def test_repository_stores_translation_separately_and_title_change_invalidates_cache(
    tmp_path: Path, listing_factory: Callable[..., PropertyListing]
) -> None:
    engine = create_database_engine(f"sqlite:///{tmp_path / 'translations.db'}")
    initialize_database(engine)
    repository = ListingRepository(sessionmaker(engine, expire_on_commit=False))
    listing = listing_factory(title="Polski tytuł")
    original_identity = listing.source_listing_id
    repository.upsert_observation(listing)
    repository.save_title_translation(
        listing.source, listing.source_listing_id, listing.title, "Türkçe başlık"
    )

    stored = repository.get_listing(listing.source, listing.source_listing_id)
    assert stored is not None
    assert stored.title == "Polski tytuł"
    assert stored.source_listing_id == original_identity
    assert repository.get_title_translation(
        listing.source, listing.source_listing_id, listing.title
    ) == "Türkçe başlık"
    with repository.session_factory.begin() as session:
        record = session.scalar(select(ListingRecord))
        assert record is not None
        assert record.translation_normalization_version == (
            TRANSLATION_NORMALIZATION_VERSION
        )
        record.translation_normalization_version = (
            TRANSLATION_NORMALIZATION_VERSION - 1
        )
    assert repository.get_title_translation(
        listing.source, listing.source_listing_id, listing.title
    ) is None

    changed = listing.model_copy(update={"title": "Zmieniony tytuł"})
    repository.upsert_observation(changed)
    assert repository.get_title_translation(
        changed.source, changed.source_listing_id, changed.title
    ) is None
    engine.dispose()


def test_connection_command_makes_one_sanitized_request(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    provider = FakeProvider(result="Balkonlu ve otoparklı daire")
    monkeypatch.setattr(
        test_connection.TranslationSettings,
        "from_environment",
        lambda: object(),
    )
    monkeypatch.setattr(
        test_connection,
        "create_translation_provider",
        lambda settings: provider,
    )

    exit_code = test_connection.main()
    output = capsys.readouterr().out.splitlines()

    assert exit_code == 0
    assert provider.calls == [(test_connection.SOURCE_TEXT, "PL", "TR")]
    assert output == [
        f"Source text: {test_connection.SOURCE_TEXT}",
        "Translated text: Balkonlu ve otoparklı daire",
        "Status: SUCCESS",
    ]


def test_connection_failure_does_not_print_exception(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    provider = FakeProvider(error=RuntimeError("sensitive transport detail"))
    monkeypatch.setattr(
        test_connection.TranslationSettings,
        "from_environment",
        lambda: object(),
    )
    monkeypatch.setattr(
        test_connection,
        "create_translation_provider",
        lambda settings: provider,
    )

    assert test_connection.main() == 1
    output = capsys.readouterr().out
    assert "sensitive transport detail" not in output
    assert "Translated text: <unavailable>" in output
    assert "Status: FAILURE" in output
