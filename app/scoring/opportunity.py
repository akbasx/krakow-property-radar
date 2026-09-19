"""Deterministic, profile-relative opportunity scoring without market claims."""

from dataclasses import dataclass
from enum import StrEnum
from math import exp

from app.filters.hard_filter import FilterDecision, FilterResult
from app.models.property_listing import PropertyCondition, PropertyListing
from app.models.search_profile import SearchProfile
from app.normalize import effective_property_condition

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

        budget_headroom = self.profile.price.hard_max_pln - listing.price_pln
        if budget_headroom > 0:
            points += min(30.0, 30.0 * budget_headroom / self.profile.price.hard_max_pln)
            reasons.append(f"Price is {budget_headroom:,} PLN below budget cap")

        extra_area = listing.area_m2 - self.profile.area.min_m2
        if extra_area > 0:
            points += 25.0 * (1.0 - exp(-extra_area / 35.0))
            reasons.append(f"Large area: {listing.area_m2:g} m²")

        outside_city = listing.city.casefold() != self.profile.location.city.casefold()
        if outside_city:
            cautions.append("Outside Kraków — value advantage not yet verified")
        else:
            points += 15
            if self._is_preferred_area(listing):
                points += 10
                reasons.append("Preferred Kraków area")

        if listing.has_parking is True:
            points += 15
            reasons.append("Parking confirmed")
        elif listing.has_parking is None:
            cautions.append("Parking information unknown")

        if listing.has_garden is True:
            points += 7
            reasons.append("Garden confirmed")
        if listing.has_terrace is True:
            points += 4
            reasons.append("Terrace confirmed")
        if listing.has_balcony is True:
            points += 2
            reasons.append("Balcony confirmed")

        if listing.construction_year is None:
            cautions.append("Construction year unknown")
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
            points += 5
            reasons.append(f"Condition confirmed: {condition.value.replace('_', ' ')}")
        elif condition is PropertyCondition.NEEDS_RENOVATION:
            # This is an explicit negative fact, not an inference from missing data.
            points -= 10
            cautions.append("Major renovation required")

        score = max(0, min(100, round(points)))
        if outside_city and self.profile.outside_city.requires_value_advantage:
            # Without a benchmark, size alone cannot create the strongest recommendation.
            positive_groups = sum(
                (
                    budget_headroom >= self.profile.price.hard_max_pln * 0.1,
                    extra_area >= self.profile.area.min_m2 * 0.25,
                    listing.has_parking is True,
                    any((listing.has_garden is True, listing.has_terrace is True)),
                    listing.construction_year is not None
                    and listing.construction_year
                    >= self.profile.construction.preferred_min_year,
                    condition in preferred_conditions,
                )
            )
            if positive_groups < 3:
                score = min(score, 79)
                cautions.append("Stronger verified profile advantages required for top tier")

        return OpportunityScore(score, tier_for_score(score), reasons, cautions)

    def _is_preferred_area(self, listing: PropertyListing) -> bool:
        known_areas = {
            value.casefold()
            for value in (listing.district, listing.neighbourhood)
            if value
        }
        return any(area.casefold() in known_areas for area in self.profile.preferred_areas)
