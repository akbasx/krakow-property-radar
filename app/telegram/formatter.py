"""Plain-text Telegram alert formatting."""

from app.events.models import ListingEventType
from app.models.property_listing import PropertyListing
from app.monitoring.service import MonitoringResult


class TelegramMessageFormatter:
    """Render supported monitoring events without Telegram parse modes."""

    def format(self, result: MonitoringResult) -> str:
        event = result.listing_event
        if event is None:
            raise ValueError("Cannot format a notification without a listing event.")
        if event.event_type is ListingEventType.NEW:
            heading = "🏠 NEW PROPERTY"
            price_section = f"💰 {event.current_price_pln:,} PLN"
        elif event.event_type is ListingEventType.PRICE_DROP:
            if (
                event.previous_price_pln is None
                or event.absolute_price_difference_pln is None
                or event.percentage_price_difference is None
            ):
                raise ValueError("PRICE_DROP event is missing price difference data.")
            heading = "💰 PRICE DROP"
            price_section = "\n".join(
                [
                    f"Previous: {event.previous_price_pln:,} PLN",
                    f"Current: {event.current_price_pln:,} PLN",
                    "Drop: "
                    f"{event.absolute_price_difference_pln:,} PLN "
                    f"({event.percentage_price_difference:.2f}%)",
                ]
            )
        else:
            raise ValueError(f"Unsupported notification event: {event.event_type.value}")

        listing = event.current_listing
        sections = [
            heading,
            self._location(listing),
            listing.title,
            price_section,
            "\n".join(self._property_details(listing)),
            f"Filter: {result.filter_result.decision.value}\nSource: {listing.source}",
            f"Open listing:\n{listing.url}",
        ]
        return "\n\n".join(sections)

    @staticmethod
    def _location(listing: PropertyListing) -> str:
        if listing.district:
            return f"{listing.district}, {listing.city}"
        return listing.city

    @staticmethod
    def _property_details(listing: PropertyListing) -> list[str]:
        details = [
            f"📐 {listing.area_m2:.1f} m²",
            f"📊 {listing.price_per_m2_pln:,.2f} PLN/m²",
            f"🚪 {listing.rooms} rooms",
            f"🚗 Parking: {TelegramMessageFormatter._yes_no_unknown(listing.has_parking)}",
            f"🌿 Garden: {TelegramMessageFormatter._yes_no_unknown(listing.has_garden)}",
        ]
        if listing.construction_year is not None:
            details.append(f"🏗 Built: {listing.construction_year}")
        return details

    @staticmethod
    def _yes_no_unknown(value: bool | None) -> str:
        if value is True:
            return "Yes"
        if value is False:
            return "No"
        return "Unknown"

