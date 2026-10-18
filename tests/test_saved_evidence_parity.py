"""Equivalent property evidence through each independent local HTML adapter."""

import importlib
from datetime import UTC, datetime
from pathlib import Path

import pytest
from bs4 import BeautifulSoup

from app.enrichment_readiness.analysis import evaluate
from app.enrichment_readiness.local_files import PARSERS
from app.enrichment_readiness.rules import extract, normalized_fields
from app.normalize.parking import assess_parking

FIXTURES = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 10, 18, tzinfo=UTC)


def parsed(source, text):
    if source in {"otodom", "olx"}:
        helpers = importlib.import_module(f"tests.test_{source}_html_import")
        kwargs = {"details": '<dl><dt>Liczba pokoi</dt><dd>3</dd></dl>'} if source == "olx" else {}
        html = helpers.page(helpers.card(title=text, **kwargs))
    else:
        fixture = {
            "morizon": "morizon_search_results.html",
            "gratka": "gratka_search_results.html",
            "nieruchomosci_online": "nieruchomosci_online_apartments_results.html",
            "domiporta": "domiporta_apartments_results.html",
        }[source]
        soup = BeautifulSoup((FIXTURES / fixture).read_text(encoding="utf-8"), "html.parser")
        title, description = {
            "morizon": ('[data-cy="propertyCardTitle"]', '.description__content'),
            "gratka": ('[data-cy="propertyCardTitle"]', '.description__content'),
            "nieruchomosci_online": ('h2.name a', 'p.desc'),
            "domiporta": ('h2.sneakpeak__title--bold', 'p.sneakpeak__description'),
        }[source]
        for node in soup.select(title):
            node.string = "Mieszkanie"
        for node in soup.select(description):
            node.string = text
        if source in {"morizon", "gratka"}:
            for card in soup.select('a.property-card[data-cy="propertyUrl"]'):
                if card.select_one(description) is None:
                    node = soup.new_tag("div", attrs={"class": "description__content"})
                    node.string = text
                    card.append(node)
        for node in soup.select('.attributes__box--item:has(.icon-data-year-built)'):
            node.decompose()
        html = str(soup)
    module, name = PARSERS[source]
    parser = getattr(importlib.import_module("app.inventory." + module), name)()
    result = parser.parse_html(html, observed_at=NOW)
    assert result.seeds
    return result.seeds[0].listing


@pytest.mark.parametrize("source", sorted(PARSERS))
@pytest.mark.parametrize("text,field,value", [
    ("Mieszkanie z dużym balkonem oraz miejscem postojowym", "has_parking", True),
    ("Mieszkanie z tarasem i garażem", "has_parking", True),
    ("Do mieszkania przynależy miejsce postojowe w garażu podziemnym", "has_parking", True),
    ("Prywatne stanowisko postojowe", "has_parking", True),
    ("Parking na terenie posesji", "has_parking", True),
    ("Miejsce parkingowe dodatkowo płatne 40 000 zł", "has_parking", True),
    ("Możliwość zakupu miejsca postojowego za 40 000 zł", "has_parking", True),
    ("Cena za dwa miejsca parkingowe: 40 000 zł", "has_parking", True),
    ("Brak miejsca parkingowego", "has_parking", False),
    ("Budynek z roku 2018", "construction_year", 2018),
    ("Mieszkanie w budynku z 2001 r.", "construction_year", 2001),
    ("Budynek wybudowany w 2015 roku", "construction_year", 2015),
    ("Budynek oddany do użytkowania w 2020 roku", "construction_year", 2020),
    ("Mieszkanie w stanie deweloperskim", "condition", "developer_standard"),
    ("Mieszkanie po generalnym remoncie", "condition", "fully_renovated"),
    ("Mieszkanie do remontu", "condition", "needs_renovation"),
    ("Mieszkanie: wysoki standard", "condition", "modern"),
])
def test_source_identity_does_not_change_facts(source, text, field, value):
    assert getattr(parsed(source, text), field) == value


@pytest.mark.parametrize("source", sorted(PARSERS))
@pytest.mark.parametrize("text,field", [
    ("Mieszkanie z publicznym parkingiem", "has_parking"),
    ("Mieszkanie obok budynku z garażem", "has_parking"),
    ("Parking przy ulicy", "has_parking"),
    ("Parking w pobliżu", "has_parking"),
    ("Osiedlowe miejsca parkingowe", "has_parking"),
    ("Strefa parkowania, łatwe parkowanie", "has_parking"),
    ("Agencja parking: tak dla klientów", "has_parking"),
    ("Rok remontu: 2020", "construction_year"),
    ("Modernizacja w 2019", "construction_year"),
    ("Termin oddania: 2027", "construction_year"),
    ("Planowany rok budowy: 2026", "construction_year"),
    ("Budynek zostanie oddany do użytkowania w 2026 roku", "construction_year"),
    ("Budynek z roku 2027", "construction_year"),
    ("Widok na sąsiedni budynek z roku 2010", "construction_year"),
    ("Telefon 1234, ogłoszenie 2025", "construction_year"),
    ("Dom z 2018 m² ogrodu", "construction_year"),
    ("Gotowe do zamieszkania", "condition"),
    ("Wysoki standard usług agencji", "condition"),
    ("Apartament: wysoki standard, nowoczesna architektura", "condition"),
    ("Mieszkanie do odświeżenia", "condition"),
    ("Kuchnia po generalnym remoncie", "condition"),
    ("Łazienka wyremontowana", "condition"),
    ("Budynek po generalnym remoncie", "condition"),
    ("Stan surowy zamknięty", "condition"),
    ("Dom SSZ / stan deweloperski", "condition"),
    ("Mieszkanie po generalnym remoncie. Mieszkanie do remontu", "condition"),
    ("Parking w cenie. Brak miejsca parkingowego", "has_parking"),
])
def test_false_positive_guards_across_sources(source, text, field):
    assert getattr(parsed(source, text), field) is None


def test_quote_preserves_parking_cost_and_payment_conflicts():
    quote = "Obowiązkowy zakup miejsca postojowego w garażu podziemnym za 40 000 zł"
    listing = parsed("otodom", quote)
    assert listing.parking_description == quote
    assessment = assess_parking(listing)
    assert assessment.extra_pln == 40_000
    assert normalized_fields("Mieszkanie", "Parking w cenie. " + quote, 2026)["has_parking"] is None
    listing = parsed(
        "otodom", "Apartament cena 668 100 zł. Cena za dwa miejsca parkingowe: 40 000 zł"
    )
    assert listing.parking_description == "Cena za dwa miejsca parkingowe: 40 000 zł"
    assert assess_parking(listing).extra_pln == 40_000
    # Observed Otodom shortDescription concatenates the next field after currency.
    listing = parsed(
        "otodom", "Apartament cena: 668 100 złCena za dwa miejsca parkingowe: 40 000 złUkład pokoi"
    )
    assert listing.has_parking is True
    assert listing.parking_description == "Cena za dwa miejsca parkingowe: 40 000 zł"
    assert assess_parking(listing).extra_pln == 40_000
    assert normalized_fields(
        "Mieszkanie", "Parking w cenie, cena za dwa miejsca parkingowe: 40 000 zł", 2026,
    )["has_parking"] is None


def test_evidence_resolver_keeps_conflicts_and_future_metadata():
    evidence = extract(
        "Mieszkanie po generalnym remoncie. Mieszkanie do remontu", "stored.title", 2026
    )
    row = {"id": 1, "source": "test", "source_listing_id": "1", "condition": None}
    result = evaluate(row, "condition", [e.to_dict() for e in evidence["condition"]], [])
    assert result["disposition"] == "CONFLICT"
    future = extract("Planowany rok budowy: 2027", "stored.title", 2026)["year"][0]
    assert future.details["future"] and future.details["planned"]
    assert future.confidence == "LOW"


@pytest.mark.parametrize("text", [
    "Wysoki standard usług agencji", "Wysoki standard", "Łazienka po generalnym remoncie",
    "Pokój do remontu", "Gotowe do zamieszkania", "Stan surowy zamknięty",
])
def test_scoring_condition_fallback_cannot_restore_rejected_evidence(text):
    from app.normalize import effective_property_condition

    result = effective_property_condition(explicit=None, title="Mieszkanie", description=text)
    assert result.value == "unknown"


def email_parsed(source, text):
    from app.gmail.models import NormalizedEmail
    from app.gmail.parsers import (
        GratkaEmailParser,
        MorizonEmailParser,
        NieruchomosciOnlineEmailParser,
        OtodomEmailParser,
    )
    from tests.test_otodom_parser import listing_card
    from tests.test_portal_email_parsers import portal_card

    if source == "otodom":
        html = listing_card(title="Mieszkanie 3 pokoje").replace(
            '<a href="https://contact.example.invalid">', f'<div>{text}</div><a href="https://contact.example.invalid">',
        )
        parser = OtodomEmailParser()
        sender, subject = "zapisane-wyszukiwania@alerts.otodom.pl", "Kraków mieszkania na sprzedaż"
    else:
        parser, sender, url = {
            "morizon": (MorizonEmailParser(), "powiadomienia@morizon.pl",
                        "https://www.morizon.pl/oferta/sprzedaz-mieszkanie-krakow-70m2-mzn2048050352"),
            "gratka": (GratkaEmailParser(), "powiadomienia@gratka.pl",
                       "https://gratka.pl/nieruchomosci/mieszkanie-krakow/ob/48998507"),
            "nieruchomosci_online": (NieruchomosciOnlineEmailParser(),
                                     "support@nieruchomosci-online.pl",
                                     "https://krakow.nieruchomosci-online.pl/mieszkanie/26976636.html"),
        }[source]
        html = portal_card(url, title="Mieszkanie 3 pokoje", location="Kraków, małopolskie",
                           price="700 000 zł", details=f"70 m² | 3 pokoje<div>{text}</div>")
        subject = "Odkryj 1 nowe ogłoszenie [Kraków]"
    email = NormalizedEmail("test", None, subject, sender, None, NOW, None, html, None)
    listings = parser.parse(email)
    assert len(listings) == 1
    return listings[0]


@pytest.mark.parametrize("source", ["otodom", "morizon", "gratka", "nieruchomosci_online"])
@pytest.mark.parametrize("text,field,value", [
    ("Mieszkanie z balkonem oraz miejscem postojowym", "has_parking", True),
    ("Miejsce parkingowe dodatkowo płatne 40 000 zł", "has_parking", True),
    ("Brak miejsca parkingowego", "has_parking", False),
    ("Parking publiczny w pobliżu", "has_parking", None),
    ("Miejsce postojowe", "has_parking", None),
    ("Budynek z roku 2018", "construction_year", 2018),
    ("<p>Rok budowy: <b>2018</b></p>", "construction_year", 2018),
    ("Remont w 2020", "construction_year", None),
    ("Termin oddania: 2027", "construction_year", None),
    ("Mieszkanie w stanie deweloperskim", "condition", "developer_standard"),
    ("Mieszkanie po generalnym remoncie", "condition", "fully_renovated"),
    ("Mieszkanie do remontu", "condition", "needs_renovation"),
    ("Łazienka po generalnym remoncie", "condition", None),
    ("Gotowe do zamieszkania", "condition", None),
    ("Parking w cenie. Brak miejsca parkingowego", "has_parking", None),
])
def test_authorized_email_entrypoints_obey_the_same_evidence_rules(source, text, field, value):
    assert getattr(email_parsed(source, text), field) == value


@pytest.mark.parametrize("source", ["otodom", "morizon", "gratka", "nieruchomosci_online"])
def test_email_parking_quote_does_not_absorb_the_property_price(source):
    listing = email_parsed(source, "Miejsce parkingowe dodatkowo płatne 40 000 zł")
    assert assess_parking(listing).extra_pln == 40_000
    assert listing.price_pln in {700_000, 799_000}
