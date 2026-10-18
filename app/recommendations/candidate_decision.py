"""Read-only buyer decisions from existing tiers and evidence, never new scores."""

import re
from dataclasses import dataclass
from enum import StrEnum

from app.filters import FilterDecision
from app.normalize.buyer_criteria import secondary_effect
from app.normalize.parking import assess_parking
from app.recommendations.buyer_comparison import _has_trustworthy_street
from app.scoring import RecommendationClass


class DecisionStatus(StrEnum):
    STRONG_CANDIDATE = "STRONG_CANDIDATE"
    VIEWING_CANDIDATE = "VIEWING_CANDIDATE"
    NEEDS_VERIFICATION = "NEEDS_VERIFICATION"
    LOW_PRIORITY = "LOW_PRIORITY"


class ViewingRecommendation(StrEnum):
    BOOK_VIEWING = "BOOK_VIEWING"
    VERIFY_FIRST = "VERIFY_FIRST"
    WATCH = "WATCH"
    SKIP_FOR_NOW = "SKIP_FOR_NOW"


@dataclass(frozen=True)
class Verification:
    item: str
    question: str
    critical: bool = False


@dataclass(frozen=True)
class CandidateDecision:
    status: DecisionStatus
    recommendation: ViewingRecommendation
    strengths: tuple[str, ...]
    verification: tuple[Verification, ...]
    cautions: tuple[str, ...]

    @property
    def questions(self) -> tuple[str, ...]:
        return tuple(check.question for check in self.verification[:3])


def candidate_decision(candidate, *, similar_offer_ids=()) -> CandidateDecision:
    """Secondary unknowns prompt questions but never block a viewing by themselves.

    Existing LOW_PRIORITY stays low; existing REVIEW eligibility stays WATCH unless
    a critical check requires VERIFY_FIRST. A useful eligible tier with no blocker
    can be viewed. No score cutoffs, source identity, workflow or database writes.
    """
    listing = candidate.listing
    assessment = candidate.buyer_assessment
    parking = assess_parking(listing)
    condition = assessment.detected_condition if assessment else listing.condition
    checks: list[Verification] = []
    cautions: list[str] = []

    def check(item, question, critical=False):
        checks.append(Verification(item, question, critical))

    if parking.available is None:
        check(
            "Parking unknown; verify dedicated parking",
            "Is dedicated parking available with this property?",
            True,
        )
    elif parking.available is False:
        cautions.append("Dedicated parking explicitly unavailable")
    if parking.cost_unknown:
        check(
            "Parking terms / exact cost",
            "What is the full parking price and purchase obligation?",
            True,
        )
    if condition in {None, "unknown"}:
        check(
            "Condition unknown; verify interior finish", "What is the actual unit condition?", True
        )
    elif condition in {"developer_standard", "needs_renovation"}:
        cautions.append(
            "Developer standard: interior finishing required"
            if condition == "developer_standard"
            else "Major unit renovation required"
        )
        check(
            "Finishing / renovation scope",
            "What work remains and what is the estimated cost?",
            True,
        )
    if listing.construction_year is None:
        check(
            "Construction / completion year", "What is the construction and completion year?", True
        )
    elif listing.construction_year > listing.fetched_at.year:
        cautions.append("Future advertised construction year; verify completion/handover")
        check("Completion / handover", "Is construction complete and when is handover?", True)
    if not _has_trustworthy_street(listing):
        check("Exact street/address", "What is the exact street/address?")

    # Reuse the existing disclosure bounds; these are review signals, not filters.
    if listing.price_per_m2_pln < 3000 or listing.price_per_m2_pln > 40000:
        cautions.append("Price/area outlier: verify full price and ownership scope")
        check(
            "Price / property scope",
            "Does this price buy the entire property, and what is included?",
            True,
        )
    if re.search(
        r"\budział(?:ów|u|y)?\b|\bTBS\b", listing.title + " " + (listing.description or ""), re.I
    ):
        cautions.append("Ownership scope review: share/TBS wording; verify what is being sold")
        check("Ownership scope", "What legal right and share of the property is being sold?", True)
    if listing.ownership_type == "requires_review":
        check(
            "Stated legal restriction / ambiguity",
            "What is the stated legal restriction or ambiguity?",
            True,
        )
    elif listing.ownership_type in {None, "unknown", "other"}:
        check("Ownership / KW", "What is the ownership form and is there a separate KW?")
    elif listing.ownership_type == "land_register_stated":
        check("Ownership form (KW stated)", "What ownership form is being sold?")
    if listing.building_condition == "needs_major_work":
        check(
            "Major building work",
            "What major building work is required and how will it be funded?",
            True,
        )
    elif listing.building_condition in {None, "unknown", "mixed"}:
        check("Building technical condition", "What building repairs are completed or planned?")
    if listing.admin_fee_pln_month is None:
        check("Monthly administrative fee", "What is the current monthly administrative fee?")
    if listing.property_type.value == "apartment":
        if listing.floor is None:
            check("Floor", "Which floor is the apartment on?")
        elif listing.floor >= 3 and listing.elevator is None:
            check("Elevator on higher floor", "Is there an operating elevator to this floor?", True)
    if not any(
        getattr(listing, f"{mode}_{unit}") is not None
        for mode in ("tram", "rail", "bus")
        for unit in ("meters", "minutes")
    ):
        check("Transport distance/time", "How far is the nearest tram, rail or bus stop?")
    if listing.has_garden and not listing.garden_legal_status:
        check("Garden rights", "Is the garden for exclusive use and what are its legal terms?")
    for caution in listing.buyer_criteria_cautions:
        critical = "ownership" in caution or (
            "elevator" in caution and listing.floor is not None and listing.floor >= 3
        )
        check(caution, "Can you clarify the conflicting listing facts: " + caution + "?", critical)

    _, _, secondary_cautions = secondary_effect(listing)
    cautions.extend(c for c in secondary_cautions if c not in listing.buyer_criteria_cautions)
    if listing.city.casefold() not in {"kraków", "krakow"}:
        cautions.append(f"Reported locality outside Kraków: {listing.city}; verify distance/value")
    if parking.extra_pln:
        kind = "Mandatory" if parking.mandatory else "Optional" if parking.optional else "Extra"
        cautions.append(
            f"{kind} parking: +{parking.extra_pln:,} PLN; "
            f"total with parking {parking.effective_price(listing):,} PLN"
        )
    cautions.extend(parking.cautions)
    if assessment:
        cautions.extend(
            c
            for c in assessment.cautions
            if c
            in {
                "Purchase price nearly consumes budget",
                "Area only just above minimum",
            }
            or c.startswith("Older building (")
        )
    if candidate.possible_duplicate_ids:
        cautions.append(
            "Likely duplicate (not confirmed): DB "
            + ", ".join(map(str, candidate.possible_duplicate_ids))
        )
    if similar_offer_ids:
        cautions.append(
            "Similar offer: DB "
            + ", ".join(map(str, similar_offer_ids))
            + "; possible same unit — verify (not confirmed)"
        )
    if candidate.possible_duplicate_ids or similar_offer_ids:
        check(
            "Possible cross-post / duplicate",
            "Is this the same unit as the other advertised offer?",
        )
    if candidate.confirmed_cluster_size > 1:
        cautions.append(
            f"Confirmed duplicate representative ({candidate.confirmed_cluster_size} sources)"
        )

    # The assessment already establishes budget, area, location and condition evidence.
    positives = list(assessment.positives if assessment else ())
    ordered = []
    if parking.available is True:
        ordered.append("Parking confirmed")
    for predicate in (
        lambda p: p == "Useful budget headroom",
        lambda p: p.startswith("Preferred "),
        lambda p: p.startswith("Condition:"),
        lambda p: p == "Useful size / layout",
        lambda p: p.startswith("Built "),
        lambda p: p.endswith("confirmed"),
        lambda p: (
            p
            in {
                "Higher floor with elevator",
                "Reasonable stated administrative fee",
                "Ownership/legal register explicitly stated",
                "Building renovated",
                "Building good",
            }
            or p.startswith("Explicit nearby ")
        ),
    ):
        ordered.extend(p for p in positives if predicate(p) and p not in ordered)
    # Cross-post identity should be clarified before minor running-cost details.
    priority = {
        "Exact street/address": 1,
        "Ownership / KW": 2,
        "Possible cross-post / duplicate": 3,
        "Building technical condition": 4,
    }
    checks.sort(key=lambda c: (not c.critical, priority.get(c.item, 5)))
    tier = assessment.recommendation_class if assessment else None
    if tier is RecommendationClass.LOW_PRIORITY:
        status, recommendation = DecisionStatus.LOW_PRIORITY, ViewingRecommendation.SKIP_FOR_NOW
    elif any(c.critical for c in checks):
        status = DecisionStatus.NEEDS_VERIFICATION
        recommendation = ViewingRecommendation.VERIFY_FIRST
    else:
        status = (
            DecisionStatus.STRONG_CANDIDATE
            if tier is RecommendationClass.STRONG_CANDIDATE
            else DecisionStatus.VIEWING_CANDIDATE
        )
        recommendation = (
            ViewingRecommendation.WATCH
            if assessment is None or candidate.decision is FilterDecision.REVIEW
            else ViewingRecommendation.BOOK_VIEWING
        )
    # Keep unresolved identity warnings visible even on cards with many other cautions.
    cautions = list(dict.fromkeys(cautions))
    cautions.sort(key=lambda c: not c.startswith(("Likely duplicate", "Similar offer")))
    return CandidateDecision(status, recommendation, tuple(ordered[:4]), tuple(checks),
                             tuple(cautions))
