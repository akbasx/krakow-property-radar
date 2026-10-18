"""Buyer-facing ranking layer built from factual opportunity scoring."""

from dataclasses import dataclass
from enum import StrEnum
from math import exp

from app.analytics import ListingMarketContext
from app.analytics.market_benchmark import EvidenceQuality, RelativeLabel
from app.filters import FilterDecision, FilterResult
from app.location_classification import (
    BuyerLocationClass,
    LocationClassification,
    classify_buyer_location,
    preferred_area_bonus,
)
from app.models.property_listing import PropertyCondition, PropertyListing
from app.models.search_profile import SearchProfile
from app.normalize import effective_property_condition
from app.normalize.buyer_criteria import secondary_effect
from app.normalize.parking import assess_parking
from app.scoring.opportunity import OpportunityScore


class RecommendationClass(StrEnum):
    """Plain-language purchase-candidate classes for Top Picks."""

    STRONG_CANDIDATE = "STRONG_CANDIDATE"
    WORTH_REVIEWING = "WORTH_REVIEWING"
    LOW_PRIORITY = "LOW_PRIORITY"


class RecommendationConfidence(StrEnum):
    """Confidence in the available listing facts, not a quality prediction."""

    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"


@dataclass(frozen=True, slots=True)
class BuyerAssessment:
    """Explainable buyer fit, confidence, and deliberately modest value context."""

    personal_score: int
    value_adjustment: int
    confidence: RecommendationConfidence
    ranking_score: int
    recommendation_class: RecommendationClass
    detected_condition: PropertyCondition
    positives: tuple[str, ...]
    cautions: tuple[str, ...]
    location_class: BuyerLocationClass = BuyerLocationClass.UNKNOWN
    location_locality: str = ""
    location_normalized_locality: str = ""
    location_evidence: str = ""
    location_penalty: int = 0
    value_compensation_applied: bool = False

    @property
    def useful_candidate(self) -> bool:
        return self.recommendation_class is not RecommendationClass.LOW_PRIORITY


class BuyerAssessmentService:
    """Keep eligibility, fit, value context, and data confidence separate."""

    def __init__(self, profile: SearchProfile | None = None) -> None:
        self.profile = profile

    def assess(
        self,
        listing: PropertyListing,
        filter_result: FilterResult,
        opportunity: OpportunityScore,
        market_context: ListingMarketContext | None,
    ) -> BuyerAssessment:
        if filter_result.decision is FilterDecision.REJECT:
            raise ValueError("Rejected listings cannot be purchase candidates.")

        condition = effective_property_condition(
            explicit=listing.condition,
            title=listing.title,
            description=listing.description,
        )
        location = classify_buyer_location(
            listing.city,
            self.profile.location.city if self.profile else "Kraków",
        )
        personal_score, positives, fit_cautions = self._personal_fit(
            listing, filter_result, condition, location
        )
        personal_score = max(0, personal_score - location.penalty_points)
        confidence, confidence_cautions = self._confidence(listing, condition, location)
        value_adjustment = self._value_adjustment(market_context)
        confidence_adjustment = {
            RecommendationConfidence.HIGH: 0,
            RecommendationConfidence.MEDIUM: -3,
            RecommendationConfidence.LOW: -12,
        }[confidence]
        ranking_score = max(
            0, min(100, personal_score + value_adjustment + confidence_adjustment)
        )
        recommendation_class = self._recommendation_class(
            filter_result.decision, ranking_score, confidence
        )
        if recommendation_class is RecommendationClass.STRONG_CANDIDATE and (
            condition in {PropertyCondition.UNKNOWN, PropertyCondition.DEVELOPER_STANDARD}
            or (
                listing.construction_year is not None
                and listing.construction_year > listing.fetched_at.year
            )
            or location.category is BuyerLocationClass.UNKNOWN
        ):
            recommendation_class = RecommendationClass.WORTH_REVIEWING
        value_compensation_applied = self._supports_outside_area_review(
            listing, condition, market_context, location
        )
        if location.category is BuyerLocationClass.OUTSIDE_TARGET_AREA:
            if not value_compensation_applied:
                recommendation_class = RecommendationClass.LOW_PRIORITY
            elif recommendation_class is RecommendationClass.STRONG_CANDIDATE:
                recommendation_class = RecommendationClass.WORTH_REVIEWING
            if value_compensation_applied:
                fit_cautions = (
                    *fit_cautions,
                    "Outside-area review supported by strong local evidence",
                )
        cautions = tuple(
            dict.fromkeys((*fit_cautions, *opportunity.cautions, *confidence_cautions))
        )
        return BuyerAssessment(
            personal_score=personal_score,
            value_adjustment=value_adjustment,
            confidence=confidence,
            ranking_score=ranking_score,
            recommendation_class=recommendation_class,
            detected_condition=condition,
            positives=positives,
            cautions=cautions,
            location_class=location.category,
            location_locality=location.locality,
            location_normalized_locality=location.normalized_locality,
            location_evidence=location.evidence,
            location_penalty=location.penalty_points,
            value_compensation_applied=value_compensation_applied,
        )

    def _personal_fit(
        self,
        listing: PropertyListing,
        filter_result: FilterResult,
        condition: PropertyCondition,
        location: LocationClassification,
    ) -> tuple[int, tuple[str, ...], tuple[str, ...]]:
        points = 0.0
        positives: list[str] = []
        cautions: list[str] = []

        budget_cap = self.profile.price.hard_max_pln if self.profile else 900_000
        minimum_area = self.profile.area.min_m2 if self.profile else 60
        preferred_year = (
            self.profile.construction.preferred_min_year if self.profile else 2015
        )
        profile_city = self.profile.location.city if self.profile else "Kraków"
        preferred_areas = (
            {area.casefold() for area in self.profile.preferred_areas}
            if self.profile
            else {"stare podgórze", "dębniki", "ruczaj"}
        )

        parking = assess_parking(listing)
        cautions.extend(parking.cautions)
        budget_headroom = max(0, budget_cap - parking.effective_price(listing))
        points += min(18.0, 18.0 * budget_headroom / 200_000)
        if budget_headroom >= 50_000:
            positives.append("Useful budget headroom")
        elif budget_headroom > 0:
            cautions.append("Purchase price nearly consumes budget")

        points += 12.0 * (1.0 - exp(-max(0, listing.area_m2 - minimum_area) / 35.0))
        if listing.area_m2 >= minimum_area + 5:
            positives.append("Useful size / layout")
        else:
            cautions.append("Area only just above minimum")

        if location.category is BuyerLocationClass.KRAKOW:
            points += 14
            positives.append(f"{profile_city} location")
            area_bonus = preferred_area_bonus(
                (listing.district, listing.neighbourhood), preferred_areas,
                krakow=profile_city.casefold() in {"kraków", "krakow"},
            )
            points += area_bonus
            if area_bonus:
                positives.append(
                    f"Preferred {profile_city} area" if area_bonus == 8 else
                    "Preferred south/southwest Kraków location"
                )
        elif location.category is BuyerLocationClass.NEAR_KRAKOW:
            points += 6
            positives.append("Near Kraków (approximate locality band)")
        elif location.category is BuyerLocationClass.OUTSIDE_TARGET_AREA:
            cautions.append(f"Outside {profile_city}")
        else:
            cautions.append("Location distance from Kraków is unverified")

        if parking.available is True:
            points += 24
            positives.append("Verified parking")
        elif parking.available is None:
            if not self.profile or self.profile.parking.required:
                points -= 8
            cautions.append("Parking unknown")

        if listing.construction_year is None:
            cautions.append("Construction year unknown")
        elif listing.construction_year > listing.fetched_at.year:
            cautions.append("Future construction year; completion is unverified")
        elif listing.construction_year >= preferred_year:
            points += 8
            positives.append(f"Built {listing.construction_year}")
        elif listing.construction_year < 1990:
            cautions.append(f"Older building ({listing.construction_year})")
        outdoor = 0
        if listing.has_garden is True:
            outdoor += 6
            positives.append("Garden confirmed")
        if listing.has_terrace is True:
            outdoor += 4
            positives.append("Terrace confirmed")
        if listing.has_balcony is True:
            outdoor += 2
            positives.append("Balcony confirmed")
        points += min(8, outdoor)

        if condition in {
            PropertyCondition.NEW,
            PropertyCondition.MODERN,
            PropertyCondition.FULLY_RENOVATED,
        }:
            points += 14
            positives.append(f"Condition: {condition.value.replace('_', ' ')}")
        elif condition is PropertyCondition.NEEDS_RENOVATION:
            points -= 24
            cautions.append("Major renovation/completion required")
        elif condition is PropertyCondition.DEVELOPER_STANDARD:
            points -= 12
            cautions.append("Developer standard — interior finishing required")
        else:
            cautions.append("Condition unknown")

        if filter_result.decision is FilterDecision.REVIEW:
            positives = [item for item in positives if item != f"{profile_city} location"]
        if listing.transaction_type.value == "sale":
            secondary, new_positives, new_cautions = secondary_effect(listing)
            points += secondary
            positives.extend(new_positives)
            cautions.extend(new_cautions)
        personal_score = max(0, min(100, round(points)))
        if (not self.profile or self.profile.parking.required) and (
            parking.available is None
            or parking.cost_unknown
            or parking.effective_price(listing) > budget_cap
        ):
            personal_score = min(personal_score, 64)
        return personal_score, tuple(positives), tuple(cautions)

    @staticmethod
    def _confidence(
        listing: PropertyListing,
        condition: PropertyCondition,
        location: LocationClassification,
    ) -> tuple[RecommendationConfidence, tuple[str, ...]]:
        cautions: list[str] = []
        if location.category is BuyerLocationClass.UNKNOWN:
            cautions.append("Location distance from Kraków is unverified")
        parking = assess_parking(listing)
        if parking.available is None:
            return RecommendationConfidence.LOW, tuple(
                ("Parking information unknown", *cautions)
            )
        if listing.construction_year is None:
            cautions.append("Construction year unknown")
        elif listing.construction_year > listing.fetched_at.year:
            cautions.append("Future construction year; completion is unverified")
        if parking.cost_unknown:
            cautions.append("Additional parking cost is unverified")
        if condition is PropertyCondition.UNKNOWN:
            cautions.append("Condition unknown")
        if all(
            feature is None
            for feature in (
                listing.has_garden,
                listing.has_terrace,
                listing.has_balcony,
            )
        ):
            cautions.append("Outdoor-space information unknown")
        if cautions:
            return RecommendationConfidence.MEDIUM, tuple(cautions)
        return RecommendationConfidence.HIGH, ()

    @staticmethod
    def _value_adjustment(context: ListingMarketContext | None) -> int:
        """Use evidence-backed price context as a small tie-breaker only."""

        if context is None or context.evidence_quality is EvidenceQuality.LOW:
            return 0
        if context.relative_label is RelativeLabel.LOWER_THAN_KNOWN_MEDIAN:
            return 4
        if context.relative_label is RelativeLabel.HIGHER_THAN_KNOWN_MEDIAN:
            return -2
        return 0

    def _supports_outside_area_review(
        self,
        listing: PropertyListing,
        condition: PropertyCondition,
        context: ListingMarketContext | None,
        location: LocationClassification,
    ) -> bool:
        if location.category is not BuyerLocationClass.OUTSIDE_TARGET_AREA:
            return False
        if (
            context is None
            or context.evidence_quality is not EvidenceQuality.HIGH
            or context.relative_label is not RelativeLabel.LOWER_THAN_KNOWN_MEDIAN
            or context.sensitivity_material
        ):
            return False
        preferred_conditions = {
            PropertyCondition.NEW,
            PropertyCondition.MODERN,
            PropertyCondition.FULLY_RENOVATED,
        }
        preferred_year = self.profile.construction.preferred_min_year if self.profile else 2015
        independent_fit_signals = sum((
            assess_parking(listing).available is True,
            listing.has_garden is True or listing.has_terrace is True,
            listing.construction_year is not None
            and preferred_year <= listing.construction_year <= listing.fetched_at.year,
            condition in preferred_conditions,
        ))
        return independent_fit_signals >= 2

    @staticmethod
    def _recommendation_class(
        decision: FilterDecision,
        ranking_score: int,
        confidence: RecommendationConfidence,
    ) -> RecommendationClass:
        if (
            decision in {FilterDecision.MATCH, FilterDecision.REVIEW}
            and confidence is not RecommendationConfidence.LOW
            and ranking_score >= 75
        ):
            return RecommendationClass.STRONG_CANDIDATE
        # This is deliberately below the legacy shortlist threshold: it means
        # "worth opening and checking", not a high-confidence recommendation.
        if ranking_score >= 40:
            return RecommendationClass.WORTH_REVIEWING
        return RecommendationClass.LOW_PRIORITY
