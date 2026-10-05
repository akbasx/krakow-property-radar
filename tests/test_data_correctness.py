"""Sanitized, offline regressions for the first inventory correctness pass."""

import socket
from datetime import UTC, datetime
from pathlib import Path

import pytest
from bs4 import BeautifulSoup
from sqlalchemy.orm import sessionmaker

from app.config_loader import load_search_profile
from app.database import ListingRepository, create_database_engine, initialize_database
from app.filters import HardFilterEngine
from app.gmail.models import NormalizedEmail
from app.gmail.parsers.otodom import OtodomEmailParser
from app.inventory.domiporta_html import DomiportaHtmlSnapshotParser
from app.inventory.gratka_html import GratkaHtmlSnapshotParser
from app.inventory.morizon_html import MorizonHtmlSnapshotParser
from app.inventory.olx_html import OlxHtmlSnapshotParser
from app.location_classification import canonical_city
from app.models.property_listing import PropertyCondition
from app.monitoring.inventory_quality_audit import audit_database, inspect_rows, street_flags
from app.normalize import classify_property_condition, effective_property_condition
from app.normalize.location import corroborated_street
from app.scoring import BuyerAssessmentService, OpportunityScorer
from app.telegram.client import TelegramClient
from tests.test_inventory_quality_audit import listing as audit_row
from tests.test_olx_html_import import OBSERVED_AT, card, page
from tests.test_portal_email_parsers import (
    email,
    portal_card,
)

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def fail(*args, **kwargs):
        pytest.fail("Correctness regressions must remain offline")

    monkeypatch.setattr(socket.socket, "connect", fail)
    monkeypatch.setattr(TelegramClient, "send_message", fail)


@pytest.mark.parametrize("marked", [False, True])
def test_olx_income_in_title_cannot_replace_sale_price(marked):
    html = card(title="Inwestycja | 5 pokoi | 7 150 zł miesięcznego przychodu",
                price="884 000 zł do negocjacji", area="65 m²")
    if marked:
        html = html.replace("<p>884", '<p data-testid="ad-price">884')
    listing = OlxHtmlSnapshotParser().parse_html(page(html)).seeds[0].listing
    assert listing.price_pln == 884000
    assert "price_matches_title_income" not in {
        f["category"] for f in inspect_rows(
            [audit_row(title=listing.title, price_pln=listing.price_pln)], as_of_year=2026,
        )
    }


@pytest.mark.parametrize("price", ["884\u00a0000 zł", "884\u202f000,00 zł", "884000.00 zł"])
def test_olx_sale_price_formats_and_nested_negotiation(price):
    html = card(price=price + "<span>do negocjacji</span>").replace(
        "<p>" + price, '<p data-testid="ad-price">' + price,
    )
    assert OlxHtmlSnapshotParser().parse_html(page(html)).seeds[0].listing.price_pln == 884000


@pytest.mark.parametrize("price", [
    "7 150 zł miesięcznego przychodu", "3 000 zł/miesiąc", "2 000 zł rata miesięczna",
    "13 600 zł/m²", "Cena na zapytanie", "",
])
def test_olx_missing_sale_price_does_not_use_title_or_payment(price):
    html = card(title="3 pokoje | 7150 zł", price=price).replace(
        "<p>" + price, '<p data-testid="ad-price">' + price, 1,
    )
    result = OlxHtmlSnapshotParser().parse_html(page(html))
    assert result.seeds == []
    assert result.failure_reasons == {"missing_price": 1}


def test_olx_explicit_sale_field_beats_unrelated_payment_and_ambiguous_fallback_is_skipped():
    html = card(price="884 000 zł", details="<p>7 150 zł</p>").replace(
        "<p>884", '<p data-testid="ad-price">884',
    )
    parser = OlxHtmlSnapshotParser()
    assert parser.parse_html(page(html)).seeds[0].listing.price_pln == 884000
    assert parser.parse_html(page(html.replace(' data-testid="ad-price"', ""))).seeds == []


def otodom_email(title, *, url="https://www.otodom.pl/pl/oferta/synthetic-IDtest001"):
    return NormalizedEmail(
        "synthetic", None, "Kraków domy na sprzedaż", "zapisane-wyszukiwania@alerts.otodom.pl",
        None, datetime.now(UTC), None,
        f'<div><h2>{title}</h2><p>Kraków, małopolskie</p><span>880 000 zł</span>'
        '<span>112 m²</span><span>5 pokoi</span>'
        f'<a href="{url}">Zobacz ogłoszenie</a></div>', None,
    )


@pytest.mark.parametrize("title,expected", [
    ("DOM Z OGRODEM | STAN DEWELOPERSKI | BEZ PROWIZJI", "developer_standard"),
    ("Piękne nowe domy | stan deweloperski | bez PCC", "developer_standard"),
    ("Nowe mieszkanie do wykończenia", "developer_standard"),
    ("Nowe domy | rynek pierwotny", "unknown"),
    ("Kuchnia do wykończenia", "unknown"),
    ("Dom, wysoki standard", "modern"),
    ("Dom po generalnym remoncie", "fully_renovated"),
    ("Dom do remontu", "needs_renovation"),
])
def test_otodom_current_parser_and_shared_condition_precedence(title, expected):
    parsed = OtodomEmailParser().parse(otodom_email(title))[0]
    assert classify_property_condition(title).value == expected
    assert (parsed.condition or PropertyCondition.UNKNOWN).value == expected
    if expected == "developer_standard":
        assert effective_property_condition(explicit=PropertyCondition.NEW, title=title).value == (
            expected
        )


@pytest.mark.parametrize("explicit", [PropertyCondition.MODERN, PropertyCondition.FULLY_RENOVATED,
                                     PropertyCondition.NEEDS_RENOVATION])
def test_condition_correction_does_not_override_other_explicit_facts(explicit):
    assert effective_property_condition(
        explicit=explicit, title="Dawniej stan deweloperski",
    ) is explicit


def test_developer_finish_loses_new_reward_in_both_existing_scorers():
    parsed = OtodomEmailParser().parse(otodom_email("Nowy dom | stan deweloperski"))[0]
    legacy = parsed.model_copy(update={"condition": PropertyCondition.NEW})
    profile = load_search_profile("config/search_profile.yaml")
    filtered = HardFilterEngine(profile).evaluate(legacy)
    scorer = OpportunityScorer(profile)
    corrected = scorer.score(legacy, filtered)
    assert corrected == scorer.score(parsed, filtered)
    assert "Condition confirmed: new" not in corrected.reasons
    unrelated_new = legacy.model_copy(update={"title": "Dom", "description": None})
    assert scorer.score(unrelated_new, filtered).score == corrected.score + 5
    buyer = BuyerAssessmentService(profile).assess(legacy, filtered, corrected, None)
    assert buyer.detected_condition is PropertyCondition.DEVELOPER_STANDARD
    assert "Condition: new" not in buyer.positives
    assert "Developer standard — interior finishing required" in buyer.cautions


@pytest.mark.parametrize("source,parser,url", [
    ("nieruchomosci_online", "NieruchomosciOnlineEmailParser",
     "https://krakow.nieruchomosci-online.pl/mieszkanie,na-sprzedaz/900001.html"),
    ("morizon", "MorizonEmailParser",
     "https://www.morizon.pl/oferta/sprzedaz-mieszkanie-krakow-mzn900001"),
    ("gratka", "GratkaEmailParser",
     "https://gratka.pl/nieruchomosci/mieszkanie-krakow/ob/900001"),
])
@pytest.mark.parametrize("title,street", [
    ("Mieszkanie dwupoziomowe, ul. Krakowska", "ul. Krakowska"),
    ("Dom szeregowy, ul. Polna", "ul. Polna"),
    ("Mieszkanie, ul. Jana Pawła II", "ul. Jana Pawła II"),
    ("Mieszkanie, ul. Skłodowskiej-Curie", "ul. Skłodowskiej-Curie"),
    ("Mieszkanie na os. Zielonym", None),
])
def test_email_street_is_bounded_by_source_field(source, parser, url, title, street):
    from app.gmail import parsers

    no = source == "nieruchomosci_online"
    value = email(
        sender="support@nieruchomosci-online.pl" if no else f"powiadomienia@{source}.pl",
        subject="1 nowe ogłoszenie [Kraków]" if no else "Odkryj ofertę",
        html=portal_card(url, title=title,
                         location="Kraków, małopolskie" if no else "Kraków, Podgórze",
                         price="800 000 zł", details="70 m² | 4 pokoje | marketing text"),
    )
    parsed = getattr(parsers, parser)().parse(value)[0]
    assert parsed.street == street
    assert not street_flags(audit_row(street=parsed.street, title=parsed.title))


@pytest.mark.parametrize("source,parser,url", [
    ("morizon", "MorizonEmailParser",
     "https://www.morizon.pl/oferta/sprzedaz-mieszkanie-krakow-mzn900002"),
    ("gratka", "GratkaEmailParser",
     "https://gratka.pl/nieruchomosci/mieszkanie-krakow/ob/900002"),
])
def test_title_first_alert_preserves_title_while_bounding_street(source, parser, url):
    from app.gmail import parsers

    title = "Mieszkanie do remontu, ul. Testowa"
    html = (f'<article><a href="{url}">{title}</a>'
            f'<a href="{url}">Kraków, Podgórze</a>'
            '<div>800 000 zł | 70 m² | 4 pokoje</div></article>')
    parsed = getattr(parsers, parser)().parse(email(
        sender=f"powiadomienia@{source}.pl", subject="Odkryj ofertę", html=html,
    ))[0]
    assert parsed.title == title
    assert parsed.street == "ul. Testowa"


def test_conflicting_explicit_alert_street_fields_remain_unknown():
    from app.gmail.parsers.portal_alerts import listing_from_card
    from app.models.property_listing import PropertyType

    parsed = listing_from_card(
        source="morizon", source_listing_id="mzn900003",
        url="https://www.morizon.pl/oferta/sprzedaz-mieszkanie-krakow-mzn900003",
        property_type=PropertyType.APARTMENT, title="Oferta, ul. Testowa",
        location="Kraków, Podgórze", card_text="800 000 zł | 70 m² | 4 pokoje",
        email=email(sender="powiadomienia@morizon.pl", subject="Odkryj ofertę", html=""),
        street_fields=("ul. Inna",),
    )
    assert parsed.street is None


@pytest.mark.parametrize("source,parser", [
    ("morizon", MorizonHtmlSnapshotParser), ("gratka", GratkaHtmlSnapshotParser),
])
@pytest.mark.parametrize("location,title,description,expected", [
    ("Tadeusza Szafrana, Podgórze, Kraków, małopolskie", "ul. Szafrana - oferta",
     "ul. Szafrana - mieszkanie na poddaszu Do sprzedania mieszkanie 70 m²", "ul. Szafrana"),
    ("Półłanki, Podgórze, Kraków, małopolskie", "Oferta",
     "Przy ul. Półłanki. LOKALIZACJA Inwestycja w cichej okolicy", "ul. Półłanki"),
    ("Feliksa Wrobela, Kraków, małopolskie", "Oferta",
     "ul. Wrobela- nowe mieszkania Zapraszamy", "ul. Wrobela"),
    ("Jana Pawła II, Podgórze, Kraków, małopolskie", "Oferta",
     "ul. Jana Pawła II", "ul. Jana Pawła II"),
    ("Kraków, małopolskie", "Oferta", "ul. Testowa", "ul. Testowa"),
])
def test_saved_shared_cards_use_location_corroboration(
    source, parser, location, title, description, expected,
):
    soup = BeautifulSoup((FIXTURES / f"{source}_search_results.html").read_text(
        encoding="utf8"), "html.parser")
    node = soup.select_one('a.property-card[data-cy="propertyUrl"]')
    node.select_one('[data-cy="propertyCardLocation"]').string = location
    node.select_one('[data-cy="propertyCardTitle"]').string = title
    old = node.select_one(".description__content")
    if old:
        old.decompose()
    prose = soup.new_tag("div", attrs={"class": "description__content"})
    prose.string = description
    node.append(prose)
    parsed = parser().parse_html(str(soup), observed_at=OBSERVED_AT).seeds[0].listing
    assert parsed.street == expected
    assert not street_flags(audit_row(street=parsed.street))


@pytest.mark.parametrize("source,parser", [
    ("morizon", MorizonHtmlSnapshotParser), ("gratka", GratkaHtmlSnapshotParser),
])
def test_saved_description_title_and_body_do_not_concatenate_into_street(source, parser):
    soup = BeautifulSoup((FIXTURES / f"{source}_search_results.html").read_text(
        encoding="utf8"), "html.parser")
    node = soup.select_one('a.property-card[data-cy="propertyUrl"]')
    prose = soup.new_tag("div", attrs={"class": "description__content"})
    prose.append(BeautifulSoup('<span class="description__advertisement-text">ul. Testowa</span>'
                              '<div>Przestronne mieszkanie 70 m²</div>', "html.parser"))
    node.append(prose)
    assert parser().parse_html(str(soup)).seeds[0].listing.street == "ul. Testowa"


@pytest.mark.parametrize("name,description", [
    ("Zbrojarzy", "Kamienica przy ul. Zbrojarzy. Powierzchnia po podłodze ok 100m2"),
    ("Bojki", "Kraków - ul. Bojki Przestronne, ustawne mieszkanie na piętrze"),
    ("Skłodowskiej-Curie", "ul. Skłodowskiej-Curie"),
])
def test_domiporta_uses_full_structured_location_for_snippet_boundary(name, description):
    soup = BeautifulSoup((FIXTURES / "domiporta_apartments_results.html").read_text(
        encoding="utf8"), "html.parser")
    node = soup.select_one("article.sneakpeak")
    node.select_one(".sneakpeak__title--inblock").string = f"mieszkanie Kraków, Podgórze, {name}"
    node.select_one("p.sneakpeak__description").string = description
    parsed = DomiportaHtmlSnapshotParser().parse_html(str(soup)).seeds[0].listing
    assert parsed.street == "ul. " + name
    assert not street_flags(audit_row(street=parsed.street))


def test_corroboration_preserves_long_and_numeric_names_and_does_not_guess_estate():
    for name in ("Jana Pawła II", "29 Listopada", "Marii Skłodowskiej-Curie"):
        assert corroborated_street(f"ul. {name}. Oferta", f"{name}, Kraków") == "ul. " + name
    assert corroborated_street("ul. Nieznana. Oferta", "Os. Zielone, Kraków") is None


@pytest.mark.parametrize("alias", ["Krakow", "krakow", " KRAKOW ", "Kraków"])
def test_domiporta_city_alias_uses_shared_normalization(alias):
    soup = BeautifulSoup((FIXTURES / "domiporta_apartments_results.html").read_text(
        encoding="utf8"), "html.parser")
    soup.select_one(".sneakpeak__title--inblock").string = (
        f"mieszkanie {alias}, Prądnik Biały, Górka Narodowa"
    )
    parsed = DomiportaHtmlSnapshotParser().parse_html(str(soup)).seeds[0].listing
    assert (parsed.city, parsed.district) == ("Kraków", "Prądnik Biały")
    assert canonical_city("Osiedle Jagiellońskie") == "Osiedle Jagiellońskie"
    assert canonical_city("Krakowie") == "Krakowie"


def test_sixteen_synthetic_otodom_tokens_preserve_existing_fallback_identity(tmp_path):
    engine = create_database_engine(f"sqlite:///{tmp_path / 'identities.db'}")
    initialize_database(engine)
    repository = ListingRepository(sessionmaker(engine, expire_on_commit=False))
    identities = set()
    try:
        for index in range(16):
            title = f"Dom testowy {index}"
            original = OtodomEmailParser().parse(otodom_email(
                title, url=f"https://tracking.example.test/{index}",
            ))[0]
            canonical = OtodomEmailParser().parse(otodom_email(
                title, url=f"https://www.otodom.pl/pl/oferta/synthetic-IDtest{index:03d}",
            ))[0].model_copy(update={"price_pln": 879000})
            assert canonical.source_listing_id == original.source_listing_id
            assert canonical.source_listing_id.startswith("fallback-")
            identities.add(canonical.source_listing_id)
            repository.upsert_observation(original)
            repository.upsert_observation(canonical)
        assert len(identities) == len(repository.list_listings()) == 16
        findings = audit_database(tmp_path / "identities.db", as_of_year=2026)["findings"]
        assert not any(f["category"] in {
            "malformed_identity", "url_malformed_or_host_mismatch",
            "duplicate_same_source_identity",
        } for f in findings)
    finally:
        engine.dispose()


def test_audit_of_synthetic_database_shows_target_defects_removed(tmp_path):
    path = tmp_path / "quality.db"
    engine = create_database_engine(f"sqlite:///{path}")
    initialize_database(engine)
    repository = ListingRepository(sessionmaker(engine, expire_on_commit=False))
    olx = OlxHtmlSnapshotParser().parse_html(page(card(
        title="5 pokoi | 7 150 zł miesięcznego przychodu", price="884 000 zł",
    ))).seeds[0].listing
    otodom = OtodomEmailParser().parse(otodom_email("Nowe domy | stan deweloperski"))[0]
    try:
        repository.upsert_observation(olx.model_copy(update={
            "price_pln": 7150, "street": "ul. Krakowska Mieszkanie dwupoziomowe",
        }))
        repository.upsert_observation(otodom.model_copy(update={
            "condition": PropertyCondition.NEW,
        }))
        before = audit_database(path, as_of_year=2026)
        repository.upsert_observation(olx.model_copy(update={"street": "ul. Polna"}))
        repository.upsert_observation(otodom)
        after = audit_database(path, as_of_year=2026)
        target = {"price_matches_title_income", "street_contamination_high_confidence",
                  "condition_local_text_disagreement"}
        before_categories = {f["category"] for f in before["findings"]}
        after_categories = {f["category"] for f in after["findings"]}
        assert target <= before_categories
        assert not (after_categories & target)
        assert not any("street" in c or "condition_local_text" in c for c in after_categories)
        assert after["inventory_count"] == before["inventory_count"] == 2
        assert after["integrity_check"] == ["ok"]
    finally:
        engine.dispose()
