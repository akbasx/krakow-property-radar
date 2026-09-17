"""Hard requirement evaluation for normalized property listings."""

from dataclasses import dataclass
from enum import StrEnum

from app.models.property_listing import PropertyListing
from app.models.search_profile import SearchProfile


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

        if listing.transaction_type != self.profile.transaction.type:
            rejection_reasons.append(
                f"Transaction type must be {self.profile.transaction.type.value}."
            )
        city_is_outside_profile = (
            listing.city.casefold() != self.profile.location.city.casefold()
        )
        if city_is_outside_profile and not self.profile.location.outside_city_allowed:
            rejection_reasons.append(f"City must be {self.profile.location.city}.")
        if listing.price_pln > self.profile.price.hard_max_pln:
            rejection_reasons.append(
                f"Price exceeds the hard maximum of {self.profile.price.hard_max_pln} PLN."
            )
        if listing.area_m2 < self.profile.area.min_m2:
            rejection_reasons.append(
                f"Area is below the minimum of {self.profile.area.min_m2:g} m²."
            )
        if listing.rooms < self.profile.rooms.minimum:
            rejection_reasons.append(
                f"Room count is below the minimum of {self.profile.rooms.minimum}."
            )
        if listing.property_type not in self.profile.property_types:
            rejection_reasons.append("Property type is not accepted by the search profile.")

        if self.profile.parking.required:
            if listing.has_parking is False:
                rejection_reasons.append("Parking is required but the listing has no parking.")
            elif listing.has_parking is None:
                review_reasons.append("Parking is required but its availability is unknown.")

        if rejection_reasons:
            return FilterResult(FilterDecision.REJECT, listing, rejection_reasons + review_reasons)
        if review_reasons:
            return FilterResult(FilterDecision.REVIEW, listing, review_reasons)
        return FilterResult(FilterDecision.MATCH, listing, [])
