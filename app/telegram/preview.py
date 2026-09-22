"""Credential-free local preview of supported Telegram alerts."""

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from sqlalchemy.orm import sessionmaker

from app.config_loader import load_search_profile
from app.database import ListingRepository, create_database_engine
from app.database.conversion import record_to_listing
from app.database.models import ListingRecord
from app.events import detect_listing_event
from app.filters import FilterDecision, FilterResult, HardFilterEngine
from app.manual_enrichment import effective_listing
from app.models.property_listing import PropertyListing
from app.monitoring import MonitoringResult
from app.monitoring.market_benchmark import build_market_context_service
from app.recommendations.followup import BuyerFollowupService
from app.scoring import OpportunityScorer
from app.sources import MockSourceAdapter
from app.telegram.client import TelegramClient
from app.telegram.controls import build_followup_keyboard
from app.telegram.formatter import TelegramMessageFormatter
from app.telegram.service import TelegramNotificationService
from app.telegram.settings import TelegramSettings

_DATABASE_PATH = Path("data/property_radar.db")
_TEST_PREFIX = "[TEST MESSAGE]"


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
        "--listing-id",
        type=int,
        help="Preview or send one persisted database listing ID",
    )
    parser.add_argument(
        "--send-test",
        action="store_true",
        help="Send exactly one explicit persisted-listing Telegram test message",
    )
    parser.add_argument(
        "--translated-title-tr",
        help="Use a local fake Turkish title in the non-persisted preview",
    )
    arguments = parser.parse_args(argv)
    if arguments.send_test and not arguments.persisted:
        parser.error("--send-test requires --persisted.")
    if arguments.send_test and arguments.listing_id is None:
        parser.error("--send-test requires --listing-id.")
    if arguments.listing_id is not None and not arguments.persisted:
        parser.error("--listing-id requires --persisted.")

    if arguments.persisted:
        _preview_persisted(arguments.listing_id, send_test=arguments.send_test)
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


def _preview_persisted(listing_id: int | None = None, *, send_test: bool = False) -> None:
    if not _DATABASE_PATH.is_file():
        print("No local property database exists.")
        return

    engine = create_database_engine(f"sqlite:///{_DATABASE_PATH.as_posix()}")
    try:
        repository = ListingRepository(sessionmaker(engine, expire_on_commit=False))
        if listing_id is not None:
            listing = _get_listing_by_id(repository, listing_id)
            if listing is None:
                print(f"Listing ID {listing_id} was not found.")
                return
            message = _render_persisted_test_message(repository, listing)
            if send_test:
                TelegramClient(TelegramSettings.from_environment()).send_message(
                    message,
                    reply_markup=_followup_reply_markup(repository, listing_id),
                )
                print(f"Sent Telegram test message for listing ID {listing_id}.")
                return
            print("=== PERSISTED LISTING ===")
            print(message)
            return

        service = TelegramNotificationService(dry_run=True)
        for index, listing in enumerate(repository.list_listings(), start=1):
            notification = service.notify(_preview_result(repository, listing))
            print(f"=== PERSISTED LISTING {index} ===")
            print(notification.rendered_message or "Notification policy skipped this listing.")
            print()
    finally:
        engine.dispose()


def _render_persisted_test_message(
    repository: ListingRepository, listing: PropertyListing
) -> str:
    result = _preview_result(repository, listing, include_event=False)
    return TelegramMessageFormatter().format_current_listing(result, heading=_TEST_PREFIX)


def _preview_result(
    repository: ListingRepository, listing: PropertyListing, *, include_event: bool = True
) -> MonitoringResult:
    profile = load_search_profile("config/search_profile.yaml")
    filter_engine = HardFilterEngine(profile)
    filter_result = filter_engine.evaluate(listing)
    opportunity = OpportunityScorer(profile).score(listing, filter_result)
    market_context = build_market_context_service(repository).evaluate(listing)
    return MonitoringResult(
        listing=listing,
        filter_result=filter_result,
        listing_event=detect_listing_event(listing) if include_event else None,
        persistence_skipped=False,
        persistence_skip_reason=None,
        opportunity_score=opportunity,
        market_context=market_context,
    )


def _get_listing_by_id(
    repository: ListingRepository, listing_id: int
) -> PropertyListing | None:
    with repository.session_factory() as session:
        record = session.get(ListingRecord, listing_id)
        if record is None:
            return None
        return effective_listing(session, record, record_to_listing(record))


def _followup_reply_markup(
    repository: ListingRepository, listing_id: int
) -> dict[str, object]:
    snapshot = BuyerFollowupService(repository.session_factory).get(listing_id)
    return build_followup_keyboard(snapshot.listing_id, snapshot.status)


if __name__ == "__main__":
    main()
