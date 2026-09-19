"""Read-only decision-memory report for buyer favorites and viewed homes."""

import sys
from pathlib import Path

from sqlalchemy.orm import sessionmaker

from app.config_loader import load_search_profile
from app.database import ListingRepository, create_database_engine
from app.recommendations.buyer_comparison import follow_up_questions
from app.recommendations.followup import BuyerFollowupService, FollowupStatus
from app.recommendations.service import RecommendationService, RecommendationSettings
from app.recommendations.viewing import BuyerViewingEvaluationService


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    path = Path("data/property_radar.db").resolve()
    if not path.is_file():
        print("No known inventory. Run an authorized import or monitoring first.")
        return 0
    engine = create_database_engine(f"sqlite:///file:{path.as_posix()}?mode=ro&uri=true")
    try:
        repository = ListingRepository(sessionmaker(engine, expire_on_commit=False))
        candidates = RecommendationService(
            repository,
            load_search_profile("config/search_profile.yaml"),
            RecommendationSettings.from_environment(),
        ).buyer_ranking_candidates(limit=10_000)
        ids = [candidate.database_id for candidate in candidates]
        followups = BuyerFollowupService(repository.session_factory).get_many(ids)
        evaluations = BuyerViewingEvaluationService(repository.session_factory).get_many(ids)
        print(format_favorites_report(candidates, followups, evaluations))
        return 0
    finally:
        engine.dispose()


def format_favorites_report(candidates, followups, evaluations) -> str:
    """Group manual buyer intent without changing automated ranking or scores."""

    groups = (
        ("FAVORITES", FollowupStatus.FAVORITE),
        ("VIEWED", FollowupStatus.VIEWED),
        ("UPCOMING VIEWINGS", FollowupStatus.VIEWING_BOOKED),
    )
    by_status = {status: [] for _, status in groups}
    for candidate in candidates:
        followup = followups.get(candidate.database_id)
        if followup is not None and followup.status in by_status:
            by_status[followup.status].append((candidate, followup))
    lines = ["=== BUYER DECISION MEMORY ===", "Manual observations do not alter buyer-fit scores."]
    for heading, status in groups:
        lines.extend(("", f"=== {heading} ==="))
        rows = by_status[status]
        if not rows:
            lines.append("None.")
            continue
        for candidate, followup in rows:
            lines.extend(
                _candidate_lines(candidate, followup, evaluations.get(candidate.database_id))
            )
    return "\n".join(lines)


def _candidate_lines(candidate, followup, evaluation) -> list[str]:
    listing = candidate.listing
    assessment = candidate.buyer_assessment
    assert assessment is not None
    location = ", ".join(part for part in (listing.district, listing.city) if part) or listing.city
    lines = [
        f"DB {candidate.database_id} | {followup.status.value} | {location}",
        f"  {listing.price_pln:,} PLN | {listing.area_m2:g} m² | {listing.rooms} rooms | "
        f"{assessment.recommendation_class.value}",
        f"  Viewing: {followup.viewing_at.isoformat() if followup.viewing_at else 'not recorded'}",
        "  Listing evidence: "
        f"parking={_fact(listing.has_parking)}, year={_fact(listing.construction_year)}, "
        f"condition={assessment.detected_condition.value}",
        "  Buyer observations: " + _evaluation_summary(evaluation),
        "  Missing information: "
        + ("; ".join(follow_up_questions(candidate)) or "none identified"),
    ]
    if followup.latest_note:
        lines.append(f"  Latest note: {followup.latest_note}")
    return lines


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


def _fact(value) -> str:
    if value is None:
        return "unknown"
    if isinstance(value, bool):
        return "confirmed" if value else "not included/stated"
    return str(value)


if __name__ == "__main__":
    raise SystemExit(main())
