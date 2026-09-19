"""Read-only buyer shortlist using the existing buyer-ranking assessment."""

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from sqlalchemy.orm import sessionmaker

from app.config_loader import load_search_profile
from app.database import ListingRepository, create_database_engine
from app.recommendations.buyer_comparison import format_buyer_shortlist, select_buyer_shortlist
from app.recommendations.followup import BuyerFollowupService, FollowupStatus
from app.recommendations.service import RecommendationService, RecommendationSettings


def format_shortlist(repository: ListingRepository, *, min_score: int, limit: int) -> str:
    """Render shortlisted rows in repository order."""

    rows = repository.list_shortlisted(min_score=min_score, limit=limit)
    header = "Score | Tier | Type | Location | Price | Area | Rooms | Source | Title"
    lines = [header]
    for row in rows:
        listing = row.listing
        location = ", ".join(part for part in (listing.district, listing.city) if part)
        lines.append(
            " | ".join(
                (
                    str(row.score),
                    row.tier.value,
                    listing.property_type.value,
                    location,
                    f"{listing.price_pln:,} PLN",
                    f"{listing.area_m2:g} m²",
                    str(listing.rooms),
                    listing.source,
                    _display_title(listing.title, row.translated_title_tr),
                )
            )
        )
    return "\n".join(lines)


def _display_title(original: str, translated: str | None) -> str:
    original = " ".join(original.split())
    if translated is None:
        return f"🇵🇱 {original}"
    return f"🇵🇱 {original} / 🇹🇷 {' '.join(translated.split())}"


def main(argv: Sequence[str] | None = None) -> int:
    """Print shortlist state without network access or database writes."""

    parser = argparse.ArgumentParser(description="Show read-only buyer shortlist.")
    parser.add_argument("--limit", type=int, default=10)
    parser.add_argument("--include-rejected", action="store_true")
    parser.add_argument(
        "--status", action="append", choices=[item.value for item in FollowupStatus]
    )
    arguments = parser.parse_args(argv)
    if arguments.limit < 1:
        parser.error("--limit must be at least 1")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    path = Path("data/property_radar.db").resolve()
    if not path.is_file():
        print("No known inventory. Run an authorized import or monitoring first.")
        return 0
    engine = create_database_engine(f"sqlite:///file:{path.as_posix()}?mode=ro&uri=true")
    try:
        repository = ListingRepository(sessionmaker(engine, expire_on_commit=False))
        service = RecommendationService(
            repository,
            load_search_profile("config/search_profile.yaml"),
            RecommendationSettings.from_environment(),
        )
        candidates = service.buyer_ranking_candidates(limit=10_000)
        followups = BuyerFollowupService(repository.session_factory).get_many(
            [candidate.database_id for candidate in candidates]
        )
        print(
            format_buyer_shortlist(
                select_buyer_shortlist(
                    candidates,
                    limit=arguments.limit,
                    followups_by_listing_id=followups,
                    include_rejected=arguments.include_rejected,
                    statuses=arguments.status,
                )
            )
        )
    finally:
        engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
