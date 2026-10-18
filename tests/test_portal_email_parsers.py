"""No-network tests for authorized multi-source Gmail alert parsers."""
# ruff: noqa: E501

import base64
from datetime import UTC, datetime

import pytest

from app.events import ListingEventType, detect_listing_event
from app.gmail.models import NormalizedEmail
from app.gmail.parsers import (
    GratkaEmailParser,
    MorizonEmailParser,
    NieruchomosciOnlineEmailParser,
    default_email_parsers,
)
from app.models.property_listing import PropertyCondition, PropertyType

ZL = "z\u0142"
M2 = "m\u00b2"
KRAKOW = "Krak\u00f3w"
BIEZANOW = "Bie\u017can\u00f3w-Prokocim"
MALOPOLSKIE = "ma\u0142opolskie"


def email(*, sender: str, subject: str, html: str) -> NormalizedEmail:
    return NormalizedEmail("message", None, subject, sender, None, datetime.now(UTC), None, html, None)


def tracking(host: str, target: str) -> str:
    encoded = base64.urlsafe_b64encode(target.encode()).decode().rstrip("=")
    return f"https://link.{host}/click/campaign/{encoded}/token"


def portal_card(url: str, *, title: str, location: str, price: str, details: str) -> str:
    return f'''<article><a href="{url}">{location}</a><a href="{url}">{title}</a><a href="{url}">{price}</a><div>{details}</div></article>'''


def test_gratka_sender_routing_and_canonical_identity() -> None:
    target = "https://gratka.pl/nieruchomosci/mieszkanie-krakow-biezanow-prokocim/ob/48998507?utm_source=alert"
    value = email(sender="Gratka <powiadomienia@gratka.pl>", subject="Odkryj 1 now\u0105 ofert\u0119 nieruchomo\u015bci dla Ciebie!", html=portal_card(tracking("gratka.pl", target), title=f"Nowe mieszkanie {KRAKOW} Os. Z\u0142ocie\u0144", location=f"Os. Z\u0142ocie\u0144, {BIEZANOW}", price=f"859 000 {ZL}", details=f"86,54 {M2} • 5 pokoi"))

    listings = GratkaEmailParser().parse(value)

    assert len(listings) == 1
    listing = listings[0]
    assert listing.source == "gratka"
    assert listing.source_listing_id == "48998507"
    assert listing.url == target.split("?")[0]
    assert listing.title == f"Nowe mieszkanie {KRAKOW} Os. Z\u0142ocie\u0144"
    assert listing.price_pln == 859_000
    assert listing.city == KRAKOW
    assert listing.district == BIEZANOW
    assert listing.property_type is PropertyType.APARTMENT


def test_gratka_activation_sender_is_not_an_alert() -> None:
    value = email(sender="gratka@gratka.pl", subject="Aktywuj konto w Gratka.pl", html="<p>account</p>")
    assert GratkaEmailParser().can_parse(value) is False


def test_morizon_parses_decimal_details_and_stable_identity() -> None:
    target = "https://www.morizon.pl/oferta/sprzedaz-mieszkanie-krakow-biezanow-prokocim-86m2-mzn2048050352?utm_source=alert"
    value = email(sender="powiadomienia@morizon.pl", subject="Odkryj 1 now\u0105 ofert\u0119 nieruchomo\u015bci dla Ciebie!", html=portal_card(tracking("morizon.pl", target), title=f"Nowe mieszkanie {KRAKOW} Os. Z\u0142ocie\u0144", location=f"Os. Z\u0142ocie\u0144, {BIEZANOW}", price=f"859 000 {ZL}", details=f"86.54 {M2} • 5 pokoi • 1 pi\u0119tro"))

    listings = MorizonEmailParser().parse(value)

    assert len(listings) == 1
    listing = listings[0]
    assert listing.source_listing_id == "mzn2048050352"
    assert listing.url == target.split("?")[0]
    assert listing.area_m2 == 86.54
    assert listing.rooms == 5
    assert listing.floor == 1
    assert listing.property_type is PropertyType.APARTMENT


def test_morizon_activation_mail_is_not_an_alert() -> None:
    value = email(sender="powiadomienia@morizon.pl", subject="Twoje powiadomienia o nowych ogłoszeniach są już aktywne", html="<p>active</p>")
    assert MorizonEmailParser().can_parse(value) is False


def test_nieruchomosci_online_parses_each_card_independently() -> None:
    house = "https://mnikow.nieruchomosci-online.pl/dom-wolnostojacy,z-parkingiem/26976101.html?tracking=1"
    apartment = "https://krakow.nieruchomosci-online.pl/mieszkanie,na-sprzedaz/26976636.html?tracking=1"
    html = "".join((
        portal_card(house, title="Dom z gara\u017cem Mnik\u00f3w", location=f"Mnik\u00f3w, {MALOPOLSKIE}", price=f"879 000 {ZL}", details=f"148,66 {M2} | Rodzaj domu: dom wolnostoj\u0105cy | Liczba pokoi: 5 | Powierzchnia dzia\u0142ki: 224 {M2}"),
        portal_card(apartment, title="Mieszkanie z miejscem parkingowym, ul. Piaszczysta", location=f"{KRAKOW}, {MALOPOLSKIE}", price=f"894 750 {ZL}", details=f"64,65 {M2} | Pi\u0119tro: 3/4 | Liczba pokoi: 4 | Rok budowy: 2026"),
        f"<section>Domy {KRAKOW} 15 km Mieszkania {KRAKOW} 15 km</section>",
    ))
    value = email(sender="support@nieruchomosci-online.pl", subject=f"7 nowych og\u0142osze\u0144 [Domy {KRAKOW}, Mieszkania {KRAKOW}]", html=html)

    listings = NieruchomosciOnlineEmailParser().parse(value)

    assert len(listings) == 2
    by_id = {listing.source_listing_id: listing for listing in listings}
    house_listing = by_id["26976101"]
    assert house_listing.property_type is PropertyType.HOUSE
    assert house_listing.price_pln == 879_000
    assert house_listing.area_m2 == 148.66
    assert house_listing.rooms == 5
    assert house_listing.has_parking is True
    apartment_listing = by_id["26976636"]
    assert apartment_listing.property_type is PropertyType.APARTMENT
    assert apartment_listing.price_pln == 894_750
    assert apartment_listing.area_m2 == 64.65
    assert apartment_listing.rooms == 4
    assert apartment_listing.floor == 3
    assert apartment_listing.total_floors == 4
    assert apartment_listing.construction_year == 2026
    assert "?" not in apartment_listing.url


def test_nieruchomosci_online_welcome_mail_is_not_an_alert() -> None:
    value = email(sender="support@nieruchomosci-online.pl", subject="Witaj w Nieruchomosci-online.pl! Zaczynamy?", html="<p>welcome</p>")
    assert NieruchomosciOnlineEmailParser().can_parse(value) is False


def test_nieruchomosci_online_drops_voivodeship_and_infers_explicit_garden() -> None:
    url = "https://krakow.nieruchomosci-online.pl/mieszkanie,na-sprzedaz/26976637.html"
    listing = NieruchomosciOnlineEmailParser().parse(
        email(
            sender="support@nieruchomosci-online.pl",
            subject=f"1 nowe og\u0142oszenie [{KRAKOW}]",
            html=portal_card(
                url,
                title=f"Apartament z ogr\u00f3dkiem {KRAKOW}",
                location=f"{KRAKOW}, {MALOPOLSKIE}",
                price=f"700 000 {ZL}",
                details=f"60 {M2} | 3 pokoje",
            ),
        )
    )[0]
    assert listing.city == KRAKOW
    assert listing.district is None
    assert listing.has_garden is True


def test_shared_alert_parser_normalizes_explicit_major_work_condition() -> None:
    url = "https://rzasca.nieruchomosci-online.pl/dom,na-sprzedaz/26990000.html"
    listing = NieruchomosciOnlineEmailParser().parse(
        email(
            sender="support@nieruchomosci-online.pl",
            subject=f"1 nowe ogłoszenie [{KRAKOW}]",
            html=portal_card(
                url,
                title="Dom do remontu",
                location=f"Rząska, {MALOPOLSKIE}",
                price=f"890 000 {ZL}",
                details=f"120 {M2} | 4 pokoje",
            ),
        )
    )[0]

    assert listing.condition is PropertyCondition.NEEDS_RENOVATION


def test_garden_stays_unknown_without_positive_title_evidence() -> None:
    url = "https://krakow.nieruchomosci-online.pl/mieszkanie,na-sprzedaz/26976638.html"
    listing = NieruchomosciOnlineEmailParser().parse(
        email(
            sender="support@nieruchomosci-online.pl",
            subject=f"1 nowe og\u0142oszenie [{KRAKOW}]",
            html=portal_card(
                url,
                title=f"Mieszkanie {KRAKOW}",
                location=f"{KRAKOW}, {MALOPOLSKIE}",
                price=f"700 000 {ZL}",
                details=f"60 {M2} | 3 pokoje",
            ),
        )
    )[0]
    assert listing.has_garden is None


def test_shared_alert_parser_enriches_only_explicit_card_facts() -> None:
    url = "https://krakow.nieruchomosci-online.pl/mieszkanie,na-sprzedaz/26976639.html"
    listing = NieruchomosciOnlineEmailParser().parse(
        email(
            sender="support@nieruchomosci-online.pl",
            subject=f"1 nowe ogłoszenie [{KRAKOW}]",
            html=portal_card(
                url,
                title="Mieszkanie po generalnym remoncie, ul. Testowa",
                location=f"{KRAKOW}, {MALOPOLSKIE}",
                price=f"700 000 {ZL}",
                details=f"60 {M2} | 3 pokoje | miejsce postojowe | balkon | taras | Rok budowy: 2021 | osobna kuchnia | winda",
            ),
        )
    )[0]
    # An unqualified parking mention does not establish property attachment.
    assert listing.has_parking is None
    assert listing.parking_description is None
    assert (listing.has_balcony, listing.has_terrace) == (True, True)
    assert listing.construction_year == 2021
    assert listing.condition is PropertyCondition.FULLY_RENOVATED
    assert listing.street == "ul. Testowa"


def test_registry_and_same_source_event_identity() -> None:
    parser_types = {type(parser) for parser in default_email_parsers()}
    assert {GratkaEmailParser, MorizonEmailParser, NieruchomosciOnlineEmailParser} <= parser_types
    target = "https://www.morizon.pl/oferta/sprzedaz-mieszkanie-krakow-mzn2048050352"
    value = email(sender="powiadomienia@morizon.pl", subject="Odkryj ofertę", html=portal_card(target, title="Mieszkanie Kraków", location="Kraków, Dębniki", price="859 000 zł", details="86.54 m² 5 pokoi"))
    first = MorizonEmailParser().parse(value)[0]
    second = MorizonEmailParser().parse(value)[0]
    assert detect_listing_event(second, first).event_type is ListingEventType.UNCHANGED
    lower = second.model_copy(update={"price_pln": 849_000})
    assert detect_listing_event(lower, first).event_type is ListingEventType.PRICE_DROP


@pytest.mark.parametrize("sender", ["unknown@example.test", "newsletter@gratka.pl"])
def test_unknown_senders_are_not_routed(sender: str) -> None:
    value = email(sender=sender, subject="Odkryj 1 nową ofertę", html="<article>none</article>")
    assert not any(parser.can_parse(value) for parser in default_email_parsers())
