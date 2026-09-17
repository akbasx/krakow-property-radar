"""Read-only display of persisted shortlisted listings."""

import argparse
from collections.abc import Sequence

from sqlalchemy.orm import sessionmaker

from app.database import DEFAULT_DATABASE_URL, ListingRepository, create_database_engine
from app.scoring import DEFAULT_SHORTLIST_THRESHOLD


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

    parser = argparse.ArgumentParser(description="Show persisted shortlisted listings.")
    parser.add_argument("--limit", type=int, default=20)
    parser.add_argument("--min-score", type=int, default=DEFAULT_SHORTLIST_THRESHOLD)
    arguments = parser.parse_args(argv)
    if arguments.limit < 1:
        parser.error("--limit must be at least 1")
    if not 0 <= arguments.min_score <= 100:
        parser.error("--min-score must be between 0 and 100")

    engine = create_database_engine(DEFAULT_DATABASE_URL)
    try:
        repository = ListingRepository(sessionmaker(engine, expire_on_commit=False))
        print(format_shortlist(repository, min_score=arguments.min_score, limit=arguments.limit))
    finally:
        engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
