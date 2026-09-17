"""Credential-free local preview of supported Telegram alerts."""

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from sqlalchemy.orm import sessionmaker

from app.config_loader import load_search_profile
from app.database import ListingRepository, create_database_engine
from app.events import detect_listing_event
from app.filters import FilterDecision, FilterResult, HardFilterEngine
from app.models.property_listing import PropertyListing
from app.monitoring import MonitoringResult
from app.sources import MockSourceAdapter
from app.telegram.service import TelegramNotificationService


def _monitoring_result(
    listing: PropertyListing,
    previous: PropertyListing | None = None,
    translated_title_tr: str | None = None,
) -> MonitoringResult:
    filter_result = FilterResult(FilterDecision.MATCH, listing, [])
    return MonitoringResult(
        listing=listing,
        filter_result=filter_result,
        listing_event=detect_listing_event(listing, previous),
        persistence_skipped=False,
        persistence_skip_reason=None,
        translated_title_tr=translated_title_tr,
    )


def _with_price(listing: PropertyListing, price_pln: int) -> PropertyListing:
    data = listing.model_dump(exclude={"price_per_m2_pln"})
    data["price_pln"] = price_pln
    return PropertyListing.model_validate(data)


def main(argv: Sequence[str] | None = None) -> None:
    """Print deterministic NEW and PRICE_DROP messages without network access."""

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Preview Telegram property messages.")
    parser.add_argument(
        "--persisted",
        action="store_true",
        help="Preview persisted listings as NEW without sending",
    )
    parser.add_argument(
        "--translated-title-tr",
        help="Use a local fake Turkish title in the non-persisted preview",
    )
    arguments = parser.parse_args(argv)
    if arguments.persisted:
        _preview_persisted()
        return

    listing = MockSourceAdapter().fetch_listings()[0]
    previous = _with_price(listing, 949_000)
    service = TelegramNotificationService(dry_run=True)

    new_preview = service.notify(
        _monitoring_result(listing, translated_title_tr=arguments.translated_title_tr)
    )
    drop_preview = service.notify(
        _monitoring_result(
            listing,
            previous,
            translated_title_tr=arguments.translated_title_tr,
        )
    )

    print("=== NEW ALERT PREVIEW ===")
    print(new_preview.rendered_message)
    print("\n=== PRICE DROP ALERT PREVIEW ===")
    print(drop_preview.rendered_message)


def _preview_persisted() -> None:
    database_path = Path("data/property_radar.db")
    if not database_path.is_file():
        print("No local property database exists.")
        return

    engine = create_database_engine("sqlite:///data/property_radar.db")
    try:
        repository = ListingRepository(sessionmaker(engine, expire_on_commit=False))
        filter_engine = HardFilterEngine(load_search_profile("config/search_profile.yaml"))
        service = TelegramNotificationService(dry_run=True)
        for index, listing in enumerate(repository.list_listings(), start=1):
            filter_result = filter_engine.evaluate(listing)
            result = MonitoringResult(
                listing=listing,
                filter_result=filter_result,
                listing_event=detect_listing_event(listing),
                persistence_skipped=False,
                persistence_skip_reason=None,
            )
            notification = service.notify(result)
            print(f"=== PERSISTED LISTING {index} ===")
            print(notification.rendered_message or "Notification policy skipped this listing.")
            print()
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
