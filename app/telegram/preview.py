"""Credential-free local preview of supported Telegram alerts."""

import sys

from app.events import detect_listing_event
from app.filters import FilterDecision, FilterResult
from app.models.property_listing import PropertyListing
from app.monitoring import MonitoringResult
from app.sources import MockSourceAdapter
from app.telegram.service import TelegramNotificationService


def _monitoring_result(
    listing: PropertyListing,
    previous: PropertyListing | None = None,
) -> MonitoringResult:
    filter_result = FilterResult(FilterDecision.MATCH, listing, [])
    return MonitoringResult(
        listing=listing,
        filter_result=filter_result,
        listing_event=detect_listing_event(listing, previous),
        persistence_skipped=False,
        persistence_skip_reason=None,
    )


def _with_price(listing: PropertyListing, price_pln: int) -> PropertyListing:
    data = listing.model_dump(exclude={"price_per_m2_pln"})
    data["price_pln"] = price_pln
    return PropertyListing.model_validate(data)


def main() -> None:
    """Print deterministic NEW and PRICE_DROP messages without network access."""

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    listing = MockSourceAdapter().fetch_listings()[0]
    previous = _with_price(listing, 949_000)
    service = TelegramNotificationService(dry_run=True)

    new_preview = service.notify(_monitoring_result(listing))
    drop_preview = service.notify(_monitoring_result(listing, previous))

    print("=== NEW ALERT PREVIEW ===")
    print(new_preview.rendered_message)
    print("\n=== PRICE DROP ALERT PREVIEW ===")
    print(drop_preview.rendered_message)


if __name__ == "__main__":
    main()
