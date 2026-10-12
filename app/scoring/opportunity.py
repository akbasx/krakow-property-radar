"""Deterministic, profile-relative opportunity scoring without market claims."""

from dataclasses import dataclass
from enum import StrEnum
from math import exp

from app.filters.hard_filter import FilterDecision, FilterResult
from app.location_classification import (
    BuyerLocationClass,
    classify_buyer_location,
    preferred_area_bonus,
)
from app.models.property_listing import PropertyCondition, PropertyListing
from app.models.search_profile import SearchProfile
from app.normalize import effective_property_condition
from app.normalize.parking import assess_parking

DEFAULT_SHORTLIST_THRESHOLD = 65


class OpportunityTier(StrEnum):
    """Stable score bands used by persistence and presentation."""

    HIGHLY_RECOMMENDED = "HIGHLY_RECOMMENDED"
    WORTH_REVIEWING = "WORTH_REVIEWING"
    NORMAL = "NORMAL"


@dataclass(frozen=True, slots=True)
class OpportunityScore:
    """Explainable score plus factual positive and uncertainty signals."""

    score: int
    tier: OpportunityTier
    reasons: list[str]
    cautions: list[str]

    @property
    def shortlisted(self) -> bool:
        return self.score >= DEFAULT_SHORTLIST_THRESHOLD


def tier_for_score(score: int) -> OpportunityTier:
    """Map a bounded integer score to its public tier."""

    if not 0 <= score <= 100:
        raise ValueError("Opportunity score must be between 0 and 100.")
    if score >= 80:
        return OpportunityTier.HIGHLY_RECOMMENDED
    if score >= DEFAULT_SHORTLIST_THRESHOLD:
        return OpportunityTier.WORTH_REVIEWING
    return OpportunityTier.NORMAL


class OpportunityScorer:
    """Score explicit listing facts against one active search profile."""

    def __init__(self, profile: SearchProfile) -> None:
        self.profile = profile

    def score(self, listing: PropertyListing, filter_result: FilterResult) -> OpportunityScore:
        """Return a deterministic score for a non-rejected listing."""

        if filter_result.decision is FilterDecision.REJECT:
            raise ValueError("Rejected listings must not receive an opportunity score.")

        points = 0.0
        reasons: list[str] = []
        cautions: list[str] = []
        parking = assess_parking(listing)
        cautions.extend(parking.cautions)

        budget_headroom = self.profile.price.hard_max_pln - parking.effective_price(listing)
        if budget_headroom > 0:
            points += min(18.0, 18.0 * budget_headroom / 200_000)
            label = "Price with quoted parking" if parking.extra_pln else "Price"
            reasons.append(f"{label} is {budget_headroom:,} PLN below budget cap")

        extra_area = listing.area_m2 - self.profile.area.min_m2
        if extra_area > 0:
            points += 12.0 * (1.0 - exp(-extra_area / 35.0))
            reasons.append(f"Large area: {listing.area_m2:g} m²")

        location = classify_buyer_location(listing.city, self.profile.location.city)
        if location.category is BuyerLocationClass.KRAKOW:
            points += 14
            area_bonus = preferred_area_bonus(
                (listing.district, listing.neighbourhood), self.profile.preferred_areas,
                krakow=self.profile.location.city.casefold() in {"kraków", "krakow"},
            )
            points += area_bonus
            if area_bonus:
                reasons.append(
                    "Preferred Kraków area" if area_bonus == 8 else
                    "Preferred south/southwest Kraków location"
                )
        elif location.category is BuyerLocationClass.NEAR_KRAKOW:
            points += 6
            reasons.append("Near Kraków (approximate locality band)")
        elif location.category is BuyerLocationClass.OUTSIDE_TARGET_AREA:
            cautions.append("Outside Kraków — beyond the approximate target area")
        else:
            cautions.append("Distance from Kraków is unverified for this locality")

        if parking.available is True:
            points += 24
            reasons.append("Parking confirmed")
        elif parking.available is None:
            if self.profile.parking.required:
                points -= 8
            cautions.append("Parking information unknown")

        outdoor = 0
        if listing.has_garden is True:
            outdoor += 6
            reasons.append("Garden confirmed")
        if listing.has_terrace is True:
            outdoor += 4
            reasons.append("Terrace confirmed")
        if listing.has_balcony is True:
            outdoor += 2
            reasons.append("Balcony confirmed")
        points += min(8, outdoor)

        if listing.construction_year is None:
            cautions.append("Construction year unknown")
        elif listing.construction_year > listing.fetched_at.year:
            cautions.append("Future construction year; completion is unverified")
        elif listing.construction_year >= self.profile.construction.preferred_min_year:
            points += 8
            reasons.append(f"Built in {listing.construction_year}")

        preferred_conditions = {
            PropertyCondition.NEW,
            PropertyCondition.MODERN,
            PropertyCondition.FULLY_RENOVATED,
        }
        condition = effective_property_condition(
            explicit=listing.condition,
            title=listing.title,
            description=listing.description,
        )
        if condition in preferred_conditions:
            points += 14
            reasons.append(f"Condition confirmed: {condition.value.replace('_', ' ')}")
        elif condition is PropertyCondition.NEEDS_RENOVATION:
            # This is an explicit negative fact, not an inference from missing data.
            points -= 24
            cautions.append("Major renovation required")
        elif condition is PropertyCondition.DEVELOPER_STANDARD:
            points -= 12
            cautions.append("Developer standard — interior finishing required")
        else:
            cautions.append("Condition unknown")

        score = max(0, min(100, round(points)))
        if self.profile.parking.required and (
            parking.available is None
            or parking.cost_unknown
            or parking.effective_price(listing) > self.profile.price.hard_max_pln
        ):
            score = min(score, DEFAULT_SHORTLIST_THRESHOLD - 1)
            cautions.append("Parking suitability/affordability requires review")
        if location.category is BuyerLocationClass.OUTSIDE_TARGET_AREA:
            # Market support is evaluated by BuyerAssessmentService. The
            # opportunity tier itself never treats a distant listing as top tier.
            score = min(score, 79)
            cautions.append("Outside target area cannot receive the top opportunity tier")

        return OpportunityScore(score, tier_for_score(score), reasons, cautions)
