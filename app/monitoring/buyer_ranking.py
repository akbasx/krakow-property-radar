"""Read-only report of the strongest currently known homes for this buyer."""

import argparse
import sys
from pathlib import Path

from sqlalchemy.orm import sessionmaker

from app.config_loader import load_search_profile
from app.database import ListingRepository, create_database_engine
from app.monitoring.duplicate_clusters import find_possible_candidates
from app.normalize import useful_layout_details
from app.recommendations.service import RecommendationService, RecommendationSettings
from app.scoring import RecommendationClass


def format_buyer_ranking(candidates, *, possible_context=None) -> str:
    """Render buyer fit evidence without triggering delivery or translation."""

    possible_context = possible_context or {}
    lines = [
        "=== BUYER RANKING: STRONGEST CURRENTLY KNOWN HOMES ===",
        "Known-inventory evidence only; availability and exact details require checking.",
    ]
    groups = (
        ("STRONG CANDIDATES", RecommendationClass.STRONG_CANDIDATE),
        ("WORTH REVIEWING", RecommendationClass.WORTH_REVIEWING),
        ("LOW PRIORITY", RecommendationClass.LOW_PRIORITY),
    )
    rank = 1
    for header, recommendation_class in groups:
        grouped = [
            candidate
            for candidate in candidates
            if candidate.buyer_assessment is not None
            and candidate.buyer_assessment.recommendation_class is recommendation_class
        ]
        if not grouped:
            continue
        lines.extend(["", f"=== {header} ==="])
        for candidate in grouped:
            review_ids = possible_context.get(candidate.database_id, ())
            lines.extend(_candidate_lines(candidate, rank, review_ids))
            rank += 1
    if len(lines) == 2:
        lines.append("No current buyer-ranking candidates in recent known inventory.")
    return "\n".join(lines)


def _candidate_lines(candidate, rank: int, review_ids: tuple[int, ...]) -> list[str]:
    listing = candidate.listing
    assessment = candidate.buyer_assessment
    assert assessment is not None
    location = ", ".join(part for part in (listing.district, listing.city) if part)
    parking_evidence = getattr(listing, "parking_description", None)
    details = "; ".join(useful_layout_details(getattr(listing, "description", None)))
    return [
        "",
        f"#{rank} | {assessment.recommendation_class.value} | "
        f"confidence {assessment.confidence.value}",
        f"Listing: DB {candidate.database_id} | {listing.source}:"
        f"{listing.source_listing_id}",
        _cluster_summary(
            candidate.confirmed_cluster_size,
            tuple(sorted(set(candidate.possible_duplicate_ids) | set(review_ids))),
        ),
        f"{listing.property_type.value.title()} | {location}",
        listing.title,
        f"{listing.price_pln:,} PLN | {listing.area_m2:g} m² | "
        f"{listing.price_per_m2_pln:,.0f} PLN/m² | {listing.rooms} rooms",
        f"Parking: {_optional_bool(listing.has_parking)}"
        f"{f' ({parking_evidence})' if parking_evidence else ''} | "
        f"Year: {listing.construction_year or 'unknown'} | "
        f"Detected condition: {assessment.detected_condition.value}",
        f"Personal fit: {assessment.personal_score}/100 | "
        f"ranking score: {assessment.ranking_score}/100",
        f"Location audit: normalized={assessment.location_normalized_locality or 'unknown'} | "
        f"class={assessment.location_class.value} | penalty={assessment.location_penalty} | "
        f"value compensation={'yes' if assessment.value_compensation_applied else 'no'} | "
        f"{assessment.location_evidence or 'no location evidence'}",
        f"Useful details: {details or 'none explicitly stated'}",
        _market_summary(candidate.market_context),
        f"Why: {'; '.join(assessment.positives[:5]) or 'No positive evidence recorded'}",
        f"Tradeoffs: {'; '.join(assessment.cautions[:5]) or 'None recorded'}",
    ]


def _market_summary(context) -> str:
    if context is None:
        return "Market context: unavailable from recent known inventory"
    return (
        "Market context: "
        f"{context.listing_price_per_m2:,.0f} PLN/m² vs "
        f"{context.benchmark_median_price_per_m2:,.0f} PLN/m² "
        f"{context.benchmark_scope_label} median "
        f"({context.delta_percent:+.1f}%, n={context.benchmark_sample_size}, "
        f"{context.evidence_quality.value})"
    )


def _cluster_summary(cluster_size: int, possible_duplicate_ids: tuple[int, ...]) -> str:
    if cluster_size > 1:
        return f"Duplicate context: confirmed cluster representative ({cluster_size} sources)"
    if possible_duplicate_ids:
        values = ", ".join(str(value) for value in possible_duplicate_ids)
        return f"Duplicate context: POSSIBLE overlap with DB {values} (not confirmed)"
    return "Duplicate context: no confirmed cross-source duplicate"


def _optional_bool(value: bool | None) -> str:
    return "unknown" if value is None else "yes" if value else "no"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=10)
    args = parser.parse_args(argv)
    if args.limit <= 0:
        parser.error("--limit must be positive")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    path = Path("data/property_radar.db").resolve()
    if not path.is_file():
        print("No known inventory. Run an authorized import or monitoring first.")
        return 0
    url = f"sqlite:///file:{path.as_posix()}?mode=ro&uri=true"
    engine = create_database_engine(url)
    try:
        repository = ListingRepository(sessionmaker(engine, expire_on_commit=False))
        service = RecommendationService(
            repository,
            load_search_profile("config/search_profile.yaml"),
            RecommendationSettings.from_environment(),
        )
        candidates = service.buyer_ranking_candidates(limit=args.limit)
        candidate_ids = {candidate.database_id for candidate in candidates}
        context: dict[int, set[int]] = {}
        if candidate_ids:
            for pair in find_possible_candidates(
                repository, listing_id=None, listing_ids=candidate_ids, min_score=75
            ):
                first, second = pair.listing_a.database_id, pair.listing_b.database_id
                if first in candidate_ids:
                    context.setdefault(first, set()).add(second)
                if second in candidate_ids:
                    context.setdefault(second, set()).add(first)
        print(format_buyer_ranking(
            candidates,
            possible_context={key: tuple(sorted(values)) for key, values in context.items()},
        ))
        return 0
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
