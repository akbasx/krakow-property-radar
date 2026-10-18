"""Local-only Otodom HTML snapshot parsing and seeded import tests."""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

from app.database import ListingRepository, create_database_engine, initialize_database
from app.database.models import ListingRecord, PriceHistoryRecord, RecommendationRecord
from app.database.repository import MONITORED_ORIGIN, SEEDED_ORIGIN
from app.inventory.otodom_html import OtodomHtmlSnapshotParser
from app.models.property_listing import PropertyType
from app.monitoring import import_otodom_html

OBSERVED_AT = datetime(2026, 9, 17, 10, 0, tzinfo=UTC)


def embedded(items):
    data = {"props": {"pageProps": {"data": {"searchAds": {"items": items}}}}}
    return '<script id="__NEXT_DATA__" type="application/json">' + json.dumps(data) + '</script>'


def test_embedded_offer_description_requires_exact_visible_url_and_title():
    html = page(card())
    item = {"slug": "przykladowe-IDabc123", "title": "Przykładowe mieszkanie w Dębnikach",
            "shortDescription": "Mieszkanie po generalnym remoncie. Budynek z roku 2018. "
                                "Do mieszkania przynależy miejsce postojowe"}
    parser = OtodomHtmlSnapshotParser()
    baseline = parser.parse_html(html, observed_at=OBSERVED_AT).seeds[0]
    seed = parser.parse_html(html + embedded([item]), observed_at=OBSERVED_AT).seeds[0]
    assert seed.listing.has_parking is True
    assert seed.listing.construction_year == 2018
    assert seed.listing.condition.value == "fully_renovated"
    assert item["shortDescription"] in seed.listing.description
    assert seed.listing.source_listing_id == baseline.listing.source_listing_id
    assert seed.alternate_source_listing_ids == baseline.alternate_source_listing_ids
    for change in ({"title": "Different offer"}, {"slug": "other-IDother"}):
        result = parser.parse_html(html + embedded([item | change]), observed_at=OBSERVED_AT)
        listing = result.seeds[0].listing
        assert listing.has_parking is listing.construction_year is listing.condition is None


def test_conflicting_or_unbound_embedded_descriptions_do_not_supply_facts():
    item = {"slug": "przykladowe-IDabc123", "title": "Przykładowe mieszkanie w Dębnikach",
            "shortDescription": "Parking w cenie"}
    parser = OtodomHtmlSnapshotParser()
    for items in ([item, item | {"shortDescription": "Parking: nie"}],
                  [{"shortDescription": "Parking w cenie"}]):
        result = parser.parse_html(page(card()) + embedded(items), observed_at=OBSERVED_AT)
        listing = result.seeds[0].listing
        assert listing.has_parking is None


def test_embedded_description_of_different_unit_area_cannot_supply_optional_facts():
    item = {"slug": "przykladowe-IDabc123", "title": "Przykładowe mieszkanie w Dębnikach",
            "shortDescription": "Mieszkanie o powierzchni 55 m2 po generalnym remoncie. "
                                "Rok budowy: 2018. Parking w cenie"}
    listing = OtodomHtmlSnapshotParser().parse_html(
        page(card()) + embedded([item]), observed_at=OBSERVED_AT,
    ).seeds[0].listing
    assert listing.has_parking is listing.construction_year is listing.condition is None
    assert listing.area_m2 == 78.5


def card(
    identity: str = "IDabc123",
    *,
    title: str = "Przykładowe mieszkanie w Dębnikach",
    price: str = "725 000 zł",
    price_per_m2: str = "9 235,67 zł/m²",
    location: str = "Kraków, Dębniki",
    include_rooms: bool = True,
    canonical_id: bool = True,
) -> str:
    identity_attribute = f'data-listing-id="{identity}"' if canonical_id else ""
    suffix = f"-{identity}.html" if canonical_id else "-bez-identyfikatora"
    rooms = "<span>3 pokoje</span>" if include_rooms else ""
    return f"""
    <article data-cy="listing-item" {identity_attribute} data-market-type="secondary">
      <a data-cy="listing-item-link" href="/pl/oferta/przykladowe{suffix}?tracking=x">
        <h2 data-cy="listing-item-title">{title}</h2>
      </a>
      <p data-cy="advert-card-address">{location}</p>
      <div data-cy="listing-item-price"><span>{price}</span><span>{price_per_m2}</span></div>
      <dl><dt>Liczba pokoi</dt><dd>{rooms}</dd>
      <dt>Cena za metr kwadratowy</dt><dd>78,5 m²</dd></dl>
    </article>
    """


def page(*cards: str) -> str:
    return (
        '<html data-property-type="apartment" data-transaction-type="sale">'
        "<head><meta charset=\"utf-8\"><title>Mieszkania na sprzedaż</title></head>"
        f"<body><h1>Mieszkania na sprzedaż Kraków</h1>{''.join(cards)}</body></html>"
    )


def test_one_listing_preserves_polish_and_unknown_optional_data() -> None:
    result = OtodomHtmlSnapshotParser().parse_html(
        page(card()), observed_at=OBSERVED_AT
    )

    assert (result.cards_found, len(result.seeds), result.failures) == (1, 1, 0)
    listing = result.seeds[0].listing
    assert listing.source == "otodom"
    assert listing.source_listing_id == "IDabc123"
    assert listing.title == "Przykładowe mieszkanie w Dębnikach"
    assert (listing.city, listing.district) == ("Kraków", "Dębniki")
    assert listing.url == "https://www.otodom.pl/pl/oferta/przykladowe-IDabc123.html"
    assert listing.price_pln == 725_000
    assert listing.area_m2 == 78.5
    assert listing.rooms == 3
    assert listing.has_parking is None
    assert listing.has_garden is None
    assert listing.has_balcony is None
    assert listing.has_terrace is None
    assert listing.construction_year is None
    assert listing.condition is None


def test_multiple_duplicate_and_malformed_cards_are_counted() -> None:
    result = OtodomHtmlSnapshotParser().parse_html(
        page(card(), card(), card("IDsecond"), card("IDbroken", include_rooms=False)),
        observed_at=OBSERVED_AT,
    )

    assert result.cards_found == 4
    assert len(result.seeds) == 2
    assert result.duplicates == 1
    assert result.failures == 1


@pytest.mark.parametrize(
    ("price", "price_per_m2", "expected"),
    [
        ("879 000 zł", "5912,82 zł/m²", 879_000),
        ("839 000 zł", "12 159,42 zł/m²", 839_000),
        ("799\u202f000 zł", "9517,57 zł/m²", 799_000),
    ],
)
def test_total_price_is_separate_from_price_per_square_metre(
    price: str, price_per_m2: str, expected: int
) -> None:
    result = OtodomHtmlSnapshotParser().parse_html(
        page(card(price=price, price_per_m2=price_per_m2)), observed_at=OBSERVED_AT
    )

    assert result.seeds[0].listing.price_pln == expected


@pytest.mark.parametrize(
    ("location", "expected_city", "expected_district"),
    [
        ("Mników, Liszki, krakowski, małopolskie", "Mników", None),
        ("Dworska 12, Zabierzów, Zabierzów, krakowski, małopolskie", "Zabierzów", None),
        ("Kosynierów, Goszyce, Kocmyrzów-Luborzyca, krakowski, małopolskie", "Goszyce", None),
        ("Ruczaj, Ruczaj, Dębniki, Kraków, małopolskie", "Kraków", "Dębniki"),
    ],
)
def test_raw_address_is_preserved_and_city_is_conservative(
    location: str, expected_city: str, expected_district: str | None
) -> None:
    listing = OtodomHtmlSnapshotParser().parse_html(
        page(card(location=location)), observed_at=OBSERVED_AT
    ).seeds[0].listing

    assert listing.description == location
    assert (listing.city, listing.district) == (expected_city, expected_district)


def test_extensionless_otodom_url_provides_canonical_id() -> None:
    html = page(card()).replace("-IDabc123.html", "-IDabc123")

    listing = OtodomHtmlSnapshotParser().parse_html(
        html, observed_at=OBSERVED_AT
    ).seeds[0].listing

    assert listing.source_listing_id == "IDabc123"


def test_explicit_source_id_wins_over_url_and_content_fallback() -> None:
    html = page(card("IDstable")).replace("-IDstable.html", "-IDfromurl.html")

    seed = OtodomHtmlSnapshotParser().parse_html(html, observed_at=OBSERVED_AT).seeds[0]

    assert seed.listing.source_listing_id == "IDstable"
    assert seed.alternate_source_listing_ids[0].startswith("fallback-")


def test_adjacent_cards_keep_title_address_and_url_together() -> None:
    result = OtodomHtmlSnapshotParser().parse_html(
        page(
            card("IDfirst", title="First home", location="First place"),
            card("IDsecond", title="Second home", location="Second place"),
        ),
        observed_at=OBSERVED_AT,
    )

    listings = {seed.listing.source_listing_id: seed.listing for seed in result.seeds}
    assert listings["IDfirst"].title == "First home"
    assert listings["IDfirst"].description == "First place"
    assert listings["IDfirst"].url.endswith("przykladowe-IDfirst.html")
    assert listings["IDsecond"].title == "Second home"
    assert listings["IDsecond"].description == "Second place"
    assert listings["IDsecond"].url.endswith("przykladowe-IDsecond.html")


def test_gallery_link_cannot_replace_primary_or_title_link() -> None:
    listing_card = card("IDprimary")
    gallery = '<a href="/pl/oferta/gallery-IDwrong"><img alt="gallery"></a>'
    listing_card = listing_card.replace(
        '<a data-cy="listing-item-link"',
        f'{gallery}<a data-cy="listing-item-link"',
    )
    parser = OtodomHtmlSnapshotParser()

    explicit = parser.parse_html(page(listing_card), observed_at=OBSERVED_AT)
    title_fallback = parser.parse_html(
        page(listing_card.replace(' data-cy="listing-item-link"', "")),
        observed_at=OBSERVED_AT,
    )

    for result in (explicit, title_fallback):
        assert result.seeds[0].listing.source_listing_id == "IDprimary"
        assert result.seeds[0].listing.url.endswith("przykladowe-IDprimary.html")


def test_promoted_duplicate_with_same_canonical_id_merges_safely() -> None:
    regular = card("IDsame")
    promoted = regular.replace("/pl/oferta/", "/hpr/pl/oferta/")

    result = OtodomHtmlSnapshotParser().parse_html(
        page(regular, promoted), observed_at=OBSERVED_AT
    )

    assert len(result.seeds) == 1
    assert result.duplicates == 1
    assert result.seeds[0].listing.source_listing_id == "IDsame"


def test_distinct_canonical_ids_do_not_merge_through_same_fallback(
    tmp_path: Path,
) -> None:
    seeds = OtodomHtmlSnapshotParser().parse_html(
        page(card("IDfirst"), card("IDsecond")), observed_at=OBSERVED_AT
    ).seeds
    assert seeds[0].alternate_source_listing_ids == (
        seeds[1].alternate_source_listing_ids
    )
    engine = create_database_engine(f"sqlite:///{tmp_path / 'identities.db'}")
    initialize_database(engine)
    repository = ListingRepository(sessionmaker(engine, expire_on_commit=False))

    for seed in seeds:
        repository.upsert_seeded_inventory(
            seed.listing,
            first_seen_at=OBSERVED_AT,
            last_seen_at=OBSERVED_AT,
            alternate_source_listing_ids=seed.alternate_source_listing_ids,
        )

    assert {item.source_listing_id for item in repository.list_listings()} == {
        "IDfirst",
        "IDsecond",
    }
    engine.dispose()


def test_url_identity_is_stable_and_excludes_price() -> None:
    parser = OtodomHtmlSnapshotParser()
    first = parser.parse_html(
        page(card(canonical_id=False, price="725 000 zł")), observed_at=OBSERVED_AT
    ).seeds[0]
    changed = parser.parse_html(
        page(card(canonical_id=False, price="700 000 zł")), observed_at=OBSERVED_AT
    ).seeds[0]

    assert first.listing.source_listing_id.startswith("url-")
    assert first.listing.source_listing_id == changed.listing.source_listing_id


def test_canonical_url_identity_precedes_content_fallback_and_ignores_tracking() -> None:
    parser = OtodomHtmlSnapshotParser()
    first = parser.parse_html(
        page(card(canonical_id=False, title="Original title")), observed_at=OBSERVED_AT
    ).seeds[0]
    changed = parser.parse_html(
        page(
            card(canonical_id=False, title="Updated marketing title").replace(
                "?tracking=x", "?utm_source=saved-search&page=2"
            )
        ),
        observed_at=OBSERVED_AT,
    ).seeds[0]

    assert first.listing.source_listing_id.startswith("url-")
    assert first.listing.source_listing_id == changed.listing.source_listing_id
    assert first.listing.url == changed.listing.url


def test_distinct_urls_with_matching_summary_facts_do_not_merge() -> None:
    result = OtodomHtmlSnapshotParser().parse_html(
        page(
            card(canonical_id=False),
            card(canonical_id=False).replace("przykladowe-bez-identyfikatora", "other-flat"),
        ),
        observed_at=OBSERVED_AT,
    )

    assert len(result.seeds) == 2
    assert result.seeds[0].listing.source_listing_id != result.seeds[1].listing.source_listing_id


def test_missing_page_context_can_use_explicit_safe_overrides() -> None:
    html = f"<html><body>{card()}</body></html>"
    assert OtodomHtmlSnapshotParser().parse_html(html).seeds == []
    parsed = OtodomHtmlSnapshotParser(
        property_type=PropertyType.APARTMENT, transaction_type="sale"
    ).parse_html(html, observed_at=OBSERVED_AT)
    assert len(parsed.seeds) == 1


def test_preview_multiple_files_deduplicates_without_database_or_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    first = tmp_path / "page1.html"
    second = tmp_path / "page2.html"
    first.write_text(page(card()), encoding="utf-8")
    second.write_text(page(card(), card("IDsecond")), encoding="utf-8")

    monkeypatch.setattr(
        import_otodom_html,
        "create_database_engine",
        lambda: pytest.fail("Preview attempted a database write"),
    )

    assert import_otodom_html.main(
        ["--file", str(first), "--file", str(second), "--preview"]
    ) == 0
    output = capsys.readouterr().out
    assert "HTML files processed: 2" in output
    assert "Listing cards found: 3" in output
    assert "Unique listings parsed: 2" in output
    assert "Duplicates skipped/merged: 1" in output
    assert "Przykładowe mieszkanie w Dębnikach" in output


def test_directory_import_is_seeded_event_free_and_does_not_downgrade_monitored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    input_directory = tmp_path / "html"
    input_directory.mkdir()
    (input_directory / "page1.html").write_text(page(card()), encoding="utf-8")
    (input_directory / "page2.htm").write_text(
        page(card(), card("IDseeded")), encoding="utf-8"
    )
    engine = create_database_engine(f"sqlite:///{tmp_path / 'inventory.db'}")
    initialize_database(engine)
    repository = ListingRepository(sessionmaker(engine, expire_on_commit=False))
    parsed_seed = OtodomHtmlSnapshotParser().parse_html(
        page(card()), observed_at=OBSERVED_AT
    ).seeds[0]
    monitored = parsed_seed.listing.model_copy(
        update={"source_listing_id": parsed_seed.alternate_source_listing_ids[0]}
    )
    repository.upsert_observation(monitored, observed_at=OBSERVED_AT)
    monkeypatch.setattr(import_otodom_html, "create_database_engine", lambda: engine)
    # Keep the real OS lock, rooted beside this test's temporary database.
    monkeypatch.setattr(
        "app.recommendations.lock.__file__", str(tmp_path / "app/recommendations/lock.py")
    )

    assert import_otodom_html.main(["--directory", str(input_directory)]) == 0
    assert (tmp_path / "logs/property_radar.lock").is_file()

    with repository.session_factory() as session:
        records = list(session.scalars(select(ListingRecord)))
        assert len(records) == 2
        origins = {record.source_listing_id: record.inventory_origin for record in records}
        assert origins[monitored.source_listing_id] == MONITORED_ORIGIN
        assert origins["IDseeded"] == SEEDED_ORIGIN
        assert session.scalar(select(func.count()).select_from(PriceHistoryRecord)) == 0
        assert session.scalar(select(func.count()).select_from(RecommendationRecord)) == 0
    resolved = repository.get_listing("otodom", "IDabc123")
    assert resolved is not None and resolved.source_listing_id == "IDabc123"
    engine.dispose()


def test_parser_performs_no_network_access(monkeypatch: pytest.MonkeyPatch) -> None:
    import socket

    monkeypatch.setattr(
        socket,
        "create_connection",
        lambda *args, **kwargs: pytest.fail("Network access attempted"),
    )
    result = OtodomHtmlSnapshotParser().parse_html(
        page(card()), observed_at=OBSERVED_AT
    )
    assert len(result.seeds) == 1
