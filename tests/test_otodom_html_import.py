"""Local-only Otodom HTML snapshot parsing and seeded import tests."""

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


def card(
    identity: str = "IDabc123",
    *,
    title: str = "Przykładowe mieszkanie w Dębnikach",
    price: str = "725 000 zł",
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
      <p data-cy="listing-item-location">{location}</p>
      <span data-cy="listing-item-price">{price}</span>
      <span>78,5 m²</span>
      {rooms}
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


def test_fallback_identity_is_stable_and_excludes_price() -> None:
    parser = OtodomHtmlSnapshotParser()
    first = parser.parse_html(
        page(card(canonical_id=False, price="725 000 zł")), observed_at=OBSERVED_AT
    ).seeds[0]
    changed = parser.parse_html(
        page(card(canonical_id=False, price="700 000 zł")), observed_at=OBSERVED_AT
    ).seeds[0]

    assert first.listing.source_listing_id.startswith("fallback-")
    assert first.listing.source_listing_id == changed.listing.source_listing_id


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

    assert import_otodom_html.main(["--directory", str(input_directory)]) == 0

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
