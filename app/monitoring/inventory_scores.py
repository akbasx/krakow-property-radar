"""Read-only score distribution and ranking for recently seen inventory."""

import argparse
import statistics
import sys
from collections import Counter
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy.orm import sessionmaker

from app.config_loader import load_search_profile
from app.database import ListingRepository, create_database_engine
from app.filters import FilterDecision, HardFilterEngine
from app.recommendations.service import RecommendationSettings


def format_inventory_scores(
    repository: ListingRepository,
    filter_engine: HardFilterEngine,
    *,
    limit: int,
    min_score: int,
    recent_since: datetime,
    show_reasons: bool = False,
) -> str:
    """Render persisted scores without requiring shortlist membership."""

    decisions: Counter[FilterDecision] = Counter()
    included = []
    for row in repository.list_scored_inventory():
        if row.last_seen_at < recent_since or row.score < min_score:
            continue
        decision = filter_engine.evaluate(row.listing).decision
        decisions[decision] += 1
        if decision is not FilterDecision.REJECT:
            included.append((row, decision))

    scores = [row.score for row, _ in included]
    lines = [
        f"Known scored listings: {len(included)}",
        f"Min score: {min(scores) if scores else 'N/A'}",
        f"Max score: {max(scores) if scores else 'N/A'}",
        f"Average score: {_format_stat(statistics.fmean(scores)) if scores else 'N/A'}",
        f"Median score: {_format_stat(statistics.median(scores)) if scores else 'N/A'}",
        "",
        f"80-100: {_band_count(scores, 80, 100)}",
        f"65-79: {_band_count(scores, 65, 79)}",
        f"50-64: {_band_count(scores, 50, 64)}",
        f"35-49: {_band_count(scores, 35, 49)}",
        f"0-34: {_band_count(scores, 0, 34)}",
        "",
        f"MATCH: {decisions[FilterDecision.MATCH]}",
        f"REVIEW: {decisions[FilterDecision.REVIEW]}",
        f"REJECT excluded: {decisions[FilterDecision.REJECT]}",
        "",
        "Rank | Score | Tier | Filter | Type | Location | Price | Area | Rooms | "
        "Source | Origin | Last Seen | Title",
    ]
    for rank, (row, decision) in enumerate(included[:limit], start=1):
        listing = row.listing
        location = ", ".join(
            part for part in (listing.district, listing.city) if part
        )
        lines.append(
            " | ".join(
                (
                    str(rank),
                    str(row.score),
                    row.tier.value,
                    decision.value,
                    listing.property_type.value,
                    location,
                    f"{listing.price_pln:,} PLN",
                    f"{listing.area_m2:g} m²",
                    str(listing.rooms),
                    listing.source,
                    row.origin,
                    row.last_seen_at.isoformat(),
                    " ".join(listing.title.split()),
                )
            )
        )
        if show_reasons:
            lines.append(f"  Reasons: {_format_details(row.reasons)}")
            lines.append(f"  Cautions: {_format_details(row.cautions)}")
    return "\n".join(lines)


def _format_stat(value: float) -> str:
    return f"{value:.2f}".rstrip("0").rstrip(".")


def _band_count(scores: list[int], minimum: int, maximum: int) -> int:
    return sum(minimum <= score <= maximum for score in scores)


def _format_details(values: list[str]) -> str:
    return "; ".join(values) if values else "None"


def main(argv: Sequence[str] | None = None) -> int:
    """Print score distribution without network access or database writes."""

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(
        description="Show persisted opportunity scores for recent inventory."
    )
    parser.add_argument("--limit", type=int, default=100)
    parser.add_argument("--min-score", type=int, default=0)
    parser.add_argument("--show-reasons", action="store_true")
    arguments = parser.parse_args(argv)
    if arguments.limit < 1:
        parser.error("--limit must be at least 1")
    if not 0 <= arguments.min_score <= 100:
        parser.error("--min-score must be between 0 and 100")

    path = Path("data/property_radar.db").resolve()
    if not path.is_file():
        parser.error(f"Database not found: {path}")
    engine = create_database_engine(f"sqlite:///file:{path.as_posix()}?mode=ro&uri=true")
    try:
        repository = ListingRepository(sessionmaker(engine, expire_on_commit=False))
        settings = RecommendationSettings.from_environment()
        output = format_inventory_scores(
            repository,
            HardFilterEngine(load_search_profile("config/search_profile.yaml")),
            limit=arguments.limit,
            min_score=arguments.min_score,
            recent_since=datetime.now(UTC) - timedelta(days=settings.max_age_days),
            show_reasons=arguments.show_reasons,
        )
        print(output)
    finally:
        engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
