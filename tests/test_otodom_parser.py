"""Tests for parsing sanitized Otodom saved-search email HTML."""

from datetime import UTC, datetime
from pathlib import Path

import pytest

from app.config_loader import load_search_profile
from app.filters import FilterDecision, HardFilterEngine
from app.gmail.models import NormalizedEmail
from app.gmail.parsers import OtodomEmailParser, default_email_parsers
from app.models.property_listing import MarketType, PropertyType
from app.telegram.presentation import canonical_listing_url

PROJECT_ROOT = Path(__file__).resolve().parents[1]
APARTMENT_SUBJECT = "Kraków +15km, mieszkania na sprzedaż, rynek pierwotny i wtórny"
HOUSE_SUBJECT = "Kraków +15km, domy na sprzedaż, rynek pierwotny i wtórny"


def listing_card(
    *,
    title: str = "Z okazji dnia otwartego ostatni segment w promocyjnej cenie!",
    location: str = "Skawina, Skawina, krakowski, małopolskie",
    price: str = "799 000 zł",
    area: str = "83,95 m²",
    rooms: str | None = "5 pokoi",
    url: str = "https://clicks.alerts.otodom.pl/listing-one",
) -> str:
    rooms_html = f"<span>{rooms}</span>" if rooms is not None else ""
    return f"""
    <div class="listing-card">
      <h2>{title}</h2>
      <p>{location}</p>
      <span>{price}</span>
      <span>9 517,57 zł/m²</span>
      <span>{area}</span>
      {rooms_html}
      <a href="https://contact.example.invalid">Skontaktuj się</a>
      <a href="{url}"><strong>Zobacz ogłoszenie</strong></a>
    </div>
    """


def alert_email(
    html: str,
    *,
    subject: str = APARTMENT_SUBJECT,
    sender: str = "Otodom <zapisane-wyszukiwania@alerts.otodom.pl>",
) -> NormalizedEmail:
    return NormalizedEmail(
        message_id="gmail-message-id",
        thread_id="gmail-thread-id",
        subject=subject,
        sender=sender,
        recipient="buyer@example.test",
        sent_at=datetime(2026, 9, 17, 8, 0, tzinfo=UTC),
        text_body=None,
        html_body=html,
        snippet="Saved search results",
    )


def test_can_parse_accepts_saved_search_alert() -> None:
    parser = OtodomEmailParser()

    assert parser.can_parse(alert_email(listing_card())) is True


@pytest.mark.parametrize(
    ("sender", "subject"),
    [
        ("powiadomienia@otodom.pl", "Potwierdź swój e-mail"),
        ("powiadomienia@otodom.pl", APARTMENT_SUBJECT),
        ("zapisane-wyszukiwania@alerts.otodom.pl", "Potwierdź swój e-mail"),
        ("newsletter@alerts.otodom.pl", APARTMENT_SUBJECT),
    ],
)
def test_can_parse_rejects_account_and_unrelated_email(sender: str, subject: str) -> None:
    assert OtodomEmailParser().can_parse(
        alert_email(listing_card(), sender=sender, subject=subject)
    ) is False


@pytest.mark.parametrize(
    ("subject", "expected_type"),
    [(APARTMENT_SUBJECT, PropertyType.APARTMENT), (HOUSE_SUBJECT, PropertyType.HOUSE)],
)
def test_property_type_comes_from_subject(
    subject: str, expected_type: PropertyType
) -> None:
    listing = OtodomEmailParser().parse(alert_email(listing_card(), subject=subject))[0]

    assert listing.property_type is expected_type


def test_extracts_normalized_listing_fields() -> None:
    listing = OtodomEmailParser().parse(alert_email(listing_card()))[0]

    assert listing.title == "Z okazji dnia otwartego ostatni segment w promocyjnej cenie!"
    assert listing.description.startswith("Skawina, Skawina, krakowski, małopolskie")
    assert listing.city == "Skawina"
    assert listing.price_pln == 799_000
    assert listing.area_m2 == 83.95
    assert listing.rooms == 5
    assert listing.url == "https://clicks.alerts.otodom.pl/listing-one"
    assert listing.transaction_type.value == "sale"
    assert listing.market_type is MarketType.UNKNOWN
    assert listing.has_parking is None
    assert listing.has_garden is None


def test_email_tracking_target_is_retained_verbatim_for_local_presentation() -> None:
    canonical = "https://www.otodom.pl/pl/oferta/example-home-IDabc123"
    tracking = (
        "https://clicks.alerts.otodom.pl/f/a/token?url="
        "https%3A%2F%2Fwww.otodom.pl%2Fpl%2Foferta%2Fexample-home-IDabc123"
    )

    listing = OtodomEmailParser().parse(alert_email(listing_card(url=tracking)))[0]

    assert listing.url == tracking
    assert canonical_listing_url(listing.url) == canonical


def test_non_breaking_spaces_are_normalized() -> None:
    html = listing_card(price="799\u00a0000\u00a0zł", area="83,95\u00a0m²")

    listing = OtodomEmailParser().parse(alert_email(html))[0]

    assert listing.price_pln == 799_000
    assert listing.area_m2 == 83.95


def test_contact_social_and_footer_links_are_ignored() -> None:
    html = f"""
    <html><body>
      <a href="https://otodom.example/logo">Otodom</a>
      {listing_card()}
      <a href="https://social.example">Instagram</a>
      <a href="https://privacy.example">Polityka prywatności</a>
      <a href="https://unsubscribe.example">Wypisz się</a>
    </body></html>
    """

    listings = OtodomEmailParser().parse(alert_email(html))

    assert len(listings) == 1
    assert listings[0].url == "https://clicks.alerts.otodom.pl/listing-one"


def test_multiple_listing_cards_are_parsed() -> None:
    html = listing_card() + listing_card(
        title="Drugie mieszkanie",
        location="Kraków, Dębniki, małopolskie",
        price="850 000 zł",
        area="70,00 m²",
        rooms="3 pokoje",
        url="https://clicks.alerts.otodom.pl/listing-two",
    )

    listings = OtodomEmailParser().parse(alert_email(html))

    assert len(listings) == 2
    assert [listing.title for listing in listings] == [
        "Z okazji dnia otwartego ostatni segment w promocyjnej cenie!",
        "Drugie mieszkanie",
    ]


@pytest.mark.parametrize(
    "html",
    [
        listing_card(rooms=None),
        listing_card(price="Cena na zapytanie"),
        "<div><h2>Incomplete card</h2><a href='x'>Zobacz ogłoszenie</a></div>",
    ],
)
def test_incomplete_card_is_skipped_safely(html: str) -> None:
    assert OtodomEmailParser().parse(alert_email(html)) == []


def test_identity_excludes_price_tracking_url_and_gmail_identity() -> None:
    parser = OtodomEmailParser()
    original = parser.parse(alert_email(listing_card()))[0]
    changed = parser.parse(
        alert_email(
            listing_card(
                price="749 000 zł",
                url="https://clicks.alerts.otodom.pl/changed-tracking-url",
            )
        )
    )[0]

    assert original.source_listing_id == changed.source_listing_id
    assert original.source_listing_id.startswith("fallback-")


def test_different_listing_has_different_identity() -> None:
    parser = OtodomEmailParser()
    first = parser.parse(alert_email(listing_card()))[0]
    second = parser.parse(alert_email(listing_card(title="A different house")))[0]

    assert first.source_listing_id != second.source_listing_id


def test_nearby_city_remains_reviewable_without_exact_distance_claim() -> None:
    listing = OtodomEmailParser().parse(alert_email(listing_card()))[0]
    profile = load_search_profile(PROJECT_ROOT / "config" / "search_profile.yaml")

    result = HardFilterEngine(profile).evaluate(listing)

    assert listing.city == "Skawina"
    assert result.decision is FilterDecision.REVIEW
    assert any("approximate locality mapping" in reason for reason in result.reasons)
    assert any("exact 15 km distance is unavailable" in reason for reason in result.reasons)
    assert any("Parking" in reason for reason in result.reasons)


def test_explicit_krakow_component_is_used_instead_of_district() -> None:
    html = listing_card(
        location="Prądnik Biały Zachód, Prądnik Biały, Kraków, małopolskie"
    )

    listing = OtodomEmailParser().parse(alert_email(html))[0]

    assert listing.city == "Kraków"
    assert listing.description.startswith(
        "Prądnik Biały Zachód, Prądnik Biały, Kraków, małopolskie"
    )


def test_default_registry_contains_otodom_parser() -> None:
    parsers = default_email_parsers()

    assert isinstance(parsers[0], OtodomEmailParser)
    assert any(isinstance(parser, OtodomEmailParser) for parser in parsers)
