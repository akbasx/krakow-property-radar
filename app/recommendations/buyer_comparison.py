"""Read-only shortlist and comparison presentation built on buyer candidates."""

from dataclasses import dataclass
from itertools import combinations

from app.analytics import relative_label_text
from app.normalize import useful_layout_details
from app.scoring import RecommendationClass
from app.telegram.presentation import condition_label


@dataclass(frozen=True, slots=True)
class BuyerShortlistEntry:
    """One existing ranked candidate plus read-only decision-support metadata."""

    candidate: object
    readiness: str
    questions: tuple[str, ...]
    followup: object | None = None


def select_buyer_shortlist(
    candidates,
    *,
    limit: int,
    followups_by_listing_id=None,
    include_rejected: bool = False,
    statuses=None,
) -> list[BuyerShortlistEntry]:
    """Keep existing ranking order, excluding low-priority candidates by default."""

    followups_by_listing_id = followups_by_listing_id or {}
    requested_statuses = set(statuses or ())
    selected = []
    for candidate in candidates:
        assessment = candidate.buyer_assessment
        followup = followups_by_listing_id.get(candidate.database_id)
        status = getattr(followup, "status", "NEW")
        status_value = getattr(status, "value", status)
        if status_value == "REJECTED" and not include_rejected:
            continue
        if requested_statuses and status_value not in requested_statuses:
            continue
        manual_priority = status_value in {"FAVORITE", "VIEWING_BOOKED"}
        if (
            assessment is None
            or assessment.recommendation_class is RecommendationClass.LOW_PRIORITY
        ) and not manual_priority:
            continue
        selected.append(
            BuyerShortlistEntry(
                candidate=candidate,
                readiness=follow_up_readiness(candidate),
                questions=follow_up_questions(candidate),
                followup=followup,
            )
        )
    selected.sort(key=lambda entry: _followup_priority(entry.followup))
    return selected[:limit]


def follow_up_readiness(candidate) -> str:
    """Classify contact readiness from verified facts, never from a new score."""

    assessment = candidate.buyer_assessment
    assert assessment is not None
    listing = candidate.listing
    critical_unknown = (
        listing.has_parking is None
        or listing.construction_year is None
        or assessment.detected_condition.value == "unknown"
        or not _has_trustworthy_street(listing)
    )
    if (
        assessment.recommendation_class is RecommendationClass.STRONG_CANDIDATE
        and not critical_unknown
    ):
        return "READY_TO_CONTACT"
    if assessment.recommendation_class is RecommendationClass.STRONG_CANDIDATE:
        return "NEEDS_INFO"
    return "NEEDS_INFO" if critical_unknown else "WEAK_FOR_NOW"


def follow_up_questions(candidate) -> tuple[str, ...]:
    """Ask only about material facts absent from the normalized listing."""

    listing = candidate.listing
    assessment = candidate.buyer_assessment
    assert assessment is not None
    questions: list[str] = []
    if listing.has_parking is None:
        questions.append("Is parking included in the price, and is it assigned/deeded?")
    if listing.construction_year is None:
        questions.append("What is the exact construction year?")
    if assessment.detected_condition.value == "unknown":
        questions.append("What is the actual condition, including any renovation costs?")
    if not _has_trustworthy_street(listing):
        questions.append("What is the exact street/address?")
    if listing.property_type.value == "apartment" and listing.floor is None:
        questions.append("Which floor is the apartment on?")
    details = set(useful_layout_details(listing.description))
    if (
        listing.property_type.value == "apartment"
        and "Elevator" not in details
        and (listing.total_floors is None or listing.total_floors >= 5)
    ):
        questions.append("Is there an elevator?")
    if listing.has_garden is True and getattr(
        listing, "garden_legal_status", None
    ) in {None, "unknown"}:
        questions.append("Is the garden for exclusive use, and what is its legal status?")
    if listing.has_terrace is True:
        questions.append("Is the terrace legally part of the unit?")
    return tuple(questions)


def format_buyer_shortlist(entries: list[BuyerShortlistEntry]) -> str:
    """Render a compact buyer-facing report without appraisal language."""

    lines = [
        "=== BUYER SHORTLIST ===",
        "Known-inventory comparison only; availability and details require checking.",
    ]
    groups = (
        ("STRONG CANDIDATES", RecommendationClass.STRONG_CANDIDATE),
        ("WORTH REVIEWING", RecommendationClass.WORTH_REVIEWING),
    )
    rank = 1
    for header, recommendation_class in groups:
        grouped = [
            entry
            for entry in entries
            if entry.candidate.buyer_assessment.recommendation_class is recommendation_class
        ]
        if not grouped:
            continue
        lines.extend(("", f"=== {header} ==="))
        for entry in grouped:
            lines.extend(_shortlist_lines(entry, rank))
            rank += 1
    if rank == 1:
        lines.append("No current STRONG_CANDIDATE or WORTH_REVIEWING listings.")
    return "\n".join(lines)


def format_property_comparison(
    candidates, *, followups_by_listing_id=None, evaluations_by_listing_id=None
) -> str:
    """Render factual pairwise tradeoffs without declaring a winner."""

    if len(candidates) < 2:
        raise ValueError("Comparison requires at least two known buyer candidates.")
    followups_by_listing_id = followups_by_listing_id or {}
    evaluations_by_listing_id = evaluations_by_listing_id or {}
    lines = [
        "=== PROPERTY COMPARISON ===",
        "Known-inventory evidence only; this report does not select an overall winner.",
    ]
    for candidate in candidates:
        lines.extend(
            (
                "",
                *_identity_and_core_lines(
                    candidate,
                    followups_by_listing_id.get(candidate.database_id),
                    evaluations_by_listing_id.get(candidate.database_id),
                ),
            )
        )
    for left, right in combinations(candidates, 2):
        lines.extend(
            (
                "",
                *_pairwise_lines(
                    left,
                    right,
                    evaluations_by_listing_id.get(left.database_id),
                    evaluations_by_listing_id.get(right.database_id),
                ),
            )
        )
    return "\n".join(lines)


def _shortlist_lines(entry: BuyerShortlistEntry, rank: int) -> list[str]:
    candidate = entry.candidate
    assessment = candidate.buyer_assessment
    assert assessment is not None
    listing = candidate.listing
    location = _location(listing)
    details = ", ".join(_verified_details(listing)) or "no extra practical facts stated"
    return [
        "",
        f"{rank}. DB {candidate.database_id} | {assessment.recommendation_class.value}",
        f"   {location}",
        f"   {listing.price_pln:,} PLN | {listing.area_m2:g} m² | {listing.rooms} rooms | "
        f"{listing.price_per_m2_pln:,.0f} PLN/m²",
        f"   Parking: {_fact(listing.has_parking)} | Confidence: {assessment.confidence.value} | "
        f"Ranked score: {assessment.ranking_score}",
        f"   Readiness: {entry.readiness}",
        f"   Follow-up: {_followup_status(entry.followup)}",
        f"   Practical facts: {details}",
        f"   {_cluster_context(candidate)}",
        f"   Market context: {_market_context(candidate.market_context)}",
        f"   Why: {'; '.join(assessment.positives[:4]) or 'No positive evidence recorded'}",
        f"   Tradeoffs: {'; '.join(assessment.cautions[:4]) or 'No tradeoffs recorded'}",
        "   Next questions: "
        + ("; ".join(entry.questions) if entry.questions else "None from available facts"),
        *(
            [f"   Latest note: {entry.followup.latest_note}"]
            if getattr(entry.followup, "latest_note", None)
            else []
        ),
    ]


def _identity_and_core_lines(candidate, followup=None, evaluation=None) -> list[str]:
    listing = candidate.listing
    assessment = candidate.buyer_assessment
    assert assessment is not None
    return [
        f"DB {candidate.database_id}: {listing.source}:{listing.source_listing_id}",
        f"Title: {listing.title}",
        f"Core: {listing.property_type.value} | {_location(listing)} | {listing.price_pln:,} PLN | "
        f"{listing.area_m2:g} m² | {listing.rooms} rooms | {listing.price_per_m2_pln:,.0f} PLN/m²",
        f"Buyer fit: {assessment.recommendation_class.value}; "
        f"personal {assessment.personal_score}; "
        f"ranked {assessment.ranking_score}; confidence {assessment.confidence.value}",
        f"Cluster context: {_cluster_context(candidate)}",
        "Verified practical facts: "
        f"{', '.join(_verified_details(listing)) or 'none explicitly stated'}",
        f"Condition: {condition_label(assessment.detected_condition)}",
        "Unknown/relevant facts: "
        f"{', '.join(_unknown_facts(candidate)) or 'none identified from this view'}",
        f"Market context: {_market_context(candidate.market_context)}",
        f"Follow-up: {_followup_status(followup)}"
        + (
            f" | viewing: {followup.viewing_at.isoformat()}"
            if getattr(followup, "viewing_at", None)
            else ""
        ),
        "Buyer observations: " + _evaluation_summary(evaluation),
        "Latest buyer note: " + (getattr(followup, "latest_note", None) or "none"),
    ]


def _pairwise_lines(left, right, left_evaluation=None, right_evaluation=None) -> list[str]:
    left_listing = left.listing
    right_listing = right.listing
    return [
        f"=== DB {left.database_id} vs DB {right.database_id}: EVIDENCE-BASED TRADEOFFS ===",
        _compare_field("Location", left, right, _location(left_listing), _location(right_listing)),
        _compare_field(
            "Budget",
            left,
            right,
            f"{left_listing.price_pln:,} PLN",
            f"{right_listing.price_pln:,} PLN",
        ),
        _compare_field(
            "Size", left, right, f"{left_listing.area_m2:g} m²", f"{right_listing.area_m2:g} m²"
        ),
        _compare_field("Rooms", left, right, str(left_listing.rooms), str(right_listing.rooms)),
        _compare_field(
            "Parking",
            left,
            right,
            _fact(left_listing.has_parking),
            _fact(right_listing.has_parking),
        ),
        _compare_field(
            "Construction year",
            left,
            right,
            _fact(left_listing.construction_year),
            _fact(right_listing.construction_year),
        ),
        _compare_field("Condition", left, right, _condition(left), _condition(right)),
        _compare_field(
            "Buyer observation",
            left,
            right,
            _evaluation_summary(left_evaluation),
            _evaluation_summary(right_evaluation),
        ),
        _compare_field(
            "Market context",
            left,
            right,
            _market_context(left.market_context),
            _market_context(right.market_context),
        ),
        "Tradeoff: Compare verified differences alongside unknown facts; "
        "no overall winner is declared.",
    ]


def _compare_field(label: str, left_candidate, right_candidate, left: str, right: str) -> str:
    return (
        f"{label}: DB {left_candidate.database_id} {left} | "
        f"DB {right_candidate.database_id} {right}"
    )


def _location(listing) -> str:
    street = listing.street if _has_trustworthy_street(listing) else None
    if street:
        normalized = street.casefold()
        district = (listing.district or listing.neighbourhood or "").casefold()
        city = (listing.city or "").casefold()
        if district and city and district in normalized and city in normalized:
            return street
    parts = [street, listing.district or listing.neighbourhood, listing.city]
    return ", ".join(part for part in parts if part) or "unknown"


def _fact(value) -> str:
    if value is None:
        return "unknown"
    if isinstance(value, bool):
        return "confirmed" if value else "not included/stated"
    return str(value)


def _condition(candidate) -> str:
    return condition_label(candidate.buyer_assessment.detected_condition)


def _verified_details(listing) -> tuple[str, ...]:
    details = []
    if listing.has_parking is not None:
        details.append(f"parking: {_fact(listing.has_parking)}")
    if listing.construction_year is not None:
        details.append(f"year: {listing.construction_year}")
    if listing.has_garden is True:
        details.append("garden: confirmed")
    if listing.has_terrace is True:
        details.append("terrace: confirmed")
    if listing.has_balcony is True:
        details.append("balcony/loggia: confirmed")
    if listing.floor is not None:
        floors = f"/{listing.total_floors}" if listing.total_floors is not None else ""
        details.append(f"floor: {listing.floor}{floors}")
    details.extend(detail.casefold() for detail in useful_layout_details(listing.description))
    return tuple(details)


def _unknown_facts(candidate) -> tuple[str, ...]:
    listing = candidate.listing
    assessment = candidate.buyer_assessment
    unknown = []
    if listing.has_parking is None:
        unknown.append("parking")
    if listing.construction_year is None:
        unknown.append("construction year")
    if assessment.detected_condition.value == "unknown":
        unknown.append("condition")
    if not _has_trustworthy_street(listing):
        unknown.append("exact street/address")
    if listing.property_type.value == "apartment" and listing.floor is None:
        unknown.append("floor")
    return tuple(unknown)


def _cluster_context(candidate) -> str:
    if candidate.confirmed_cluster_size > 1:
        return (
            "confirmed duplicate cluster representative "
            f"({candidate.confirmed_cluster_size} sources)"
        )
    if candidate.possible_duplicate_ids:
        ids = ", ".join(str(value) for value in candidate.possible_duplicate_ids)
        return f"possible duplicate context with DB {ids}; source records remain separate"
    return "no confirmed cross-source duplicate"


def _has_trustworthy_street(listing) -> bool:
    """Avoid presenting a known malformed source field as an exact address."""

    if not listing.street:
        return False
    normalized_street = " ".join(listing.street.split()).casefold()
    normalized_title = " ".join(listing.title.split()).casefold()
    descriptive_markers = ("mieszkan", "apartament", "miejsce parking", "pokoj")
    return normalized_title not in normalized_street and not any(
        marker in normalized_street for marker in descriptive_markers
    )


def _market_context(context) -> str:
    if context is None:
        return "unavailable from recent known inventory"
    return (
        f"{context.benchmark_scope_label}; "
        f"median {context.benchmark_median_price_per_m2:,.0f} PLN/m²; "
        f"difference {context.delta_percent:+.1f}%; {context.evidence_quality.value} evidence; "
        f"{relative_label_text(context.relative_label)}"
    )


def _followup_status(followup) -> str:
    status = getattr(followup, "status", "NEW")
    return getattr(status, "value", status)


def _followup_priority(followup) -> int:
    return {"FAVORITE": 0, "VIEWING_BOOKED": 1}.get(_followup_status(followup), 2)


def _evaluation_summary(evaluation) -> str:
    if evaluation is None:
        return "not recorded"
    fields = (
        ("overall", evaluation.overall_impression),
        ("condition", evaluation.condition_impression),
        ("location", evaluation.location_impression),
        ("noise", evaluation.noise_level),
        ("light", evaluation.natural_light),
        ("layout", evaluation.layout_quality),
        ("renovation", evaluation.renovation_concern),
    )
    return (
        "; ".join(
            f"{label}={value.value.replace('_', ' ').lower()}"
            for label, value in fields
            if value is not None
        )
        or "not recorded"
    )
