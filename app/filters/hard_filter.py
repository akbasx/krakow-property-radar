"""Hard requirement evaluation for normalized property listings."""

from dataclasses import dataclass
from enum import StrEnum

from app.location_classification import BuyerLocationClass, classify_buyer_location
from app.models.property_listing import PropertyListing
from app.models.search_profile import SearchProfile
from app.normalize.parking import assess_parking


class FilterDecision(StrEnum):
    """Possible outcomes of hard-filter evaluation."""

    MATCH = "MATCH"
    REJECT = "REJECT"
    REVIEW = "REVIEW"


@dataclass(frozen=True, slots=True)
class FilterResult:
    """Structured hard-filter outcome with human-readable reasons."""

    decision: FilterDecision
    listing: PropertyListing
    reasons: list[str]


class HardFilterEngine:
    """Evaluate only explicit hard requirements from a search profile."""

    def __init__(self, profile: SearchProfile) -> None:
        self.profile = profile

    def evaluate(self, listing: PropertyListing) -> FilterResult:
        rejection_reasons: list[str] = []
        review_reasons: list[str] = []
        parking = assess_parking(listing)

        if listing.transaction_type != self.profile.transaction.type:
            rejection_reasons.append(
                f"Transaction type must be {self.profile.transaction.type.value}."
            )
        location = classify_buyer_location(listing.city, self.profile.location.city)
        city_is_outside_profile = location.category is not BuyerLocationClass.KRAKOW
        if city_is_outside_profile and not self.profile.location.outside_city_allowed:
            rejection_reasons.append(f"City must be {self.profile.location.city}.")
        elif location.category is BuyerLocationClass.NEAR_KRAKOW:
            review_reasons.append(
                "Location is near the preferred city by approximate locality mapping; "
                f"an exact {self.profile.location.radius_km:g} km distance is unavailable."
            )
        elif location.category is BuyerLocationClass.OUTSIDE_TARGET_AREA:
            review_reasons.append(
                "Location is outside the approximate target area; "
                "value evidence is required for buyer review."
            )
        elif location.category is BuyerLocationClass.UNKNOWN:
            review_reasons.append(
                "Listing is outside the preferred city; "
                "distance is not classified from local evidence."
            )
        if listing.price_pln > self.profile.price.hard_max_pln:
            rejection_reasons.append(
                f"Price exceeds the hard maximum of {self.profile.price.hard_max_pln} PLN."
            )
        elif (
            parking.mandatory
            and parking.effective_price(listing) > self.profile.price.hard_max_pln
        ):
            rejection_reasons.append("Price including mandatory parking exceeds the hard maximum.")
        if listing.area_m2 < self.profile.area.min_m2:
            rejection_reasons.append(
                f"Area is below the minimum of {self.profile.area.min_m2:g} m²."
            )
        minimum_rooms = self.profile.rooms.minimum
        if minimum_rooms is not None and listing.rooms < minimum_rooms:
            rejection_reasons.append(
                f"Room count is below the minimum of {minimum_rooms}."
            )
        if listing.property_type not in self.profile.property_types:
            rejection_reasons.append("Property type is not accepted by the search profile.")

        if self.profile.parking.required:
            if parking.available is False:
                rejection_reasons.append("Parking is required but the listing has no parking.")
            elif parking.available is None:
                review_reasons.append("Parking is required but its availability is unknown.")
            if parking.cost_unknown:
                review_reasons.append("Parking purchase cost is unverified.")
            elif (
                not parking.mandatory
                and parking.extra_pln
                and parking.effective_price(listing) > self.profile.price.hard_max_pln
            ):
                review_reasons.append("Optional/quoted parking purchase exceeds the total budget.")

        if rejection_reasons:
            return FilterResult(FilterDecision.REJECT, listing, rejection_reasons + review_reasons)
        if review_reasons:
            return FilterResult(FilterDecision.REVIEW, listing, review_reasons)
        return FilterResult(FilterDecision.MATCH, listing, [])
