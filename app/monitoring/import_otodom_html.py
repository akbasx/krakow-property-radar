"""Import user-saved Otodom result HTML through the seeded inventory pipeline."""

import argparse
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy.orm import sessionmaker

from app.config_loader import load_search_profile
from app.database import ListingRepository, create_database_engine, initialize_database
from app.filters import FilterDecision, HardFilterEngine
from app.inventory.models import InventorySeed
from app.inventory.otodom_html import OtodomHtmlSnapshotParser
from app.inventory.service import InventoryService
from app.models.property_listing import PropertyType
from app.recommendations.lock import delivery_lock


def main(argv: Sequence[str] | None = None) -> int:
    arguments = _parse_arguments(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    paths = _input_paths(arguments)
    parser = OtodomHtmlSnapshotParser(
        property_type=(
            PropertyType(arguments.property_type) if arguments.property_type else None
        ),
        transaction_type=arguments.transaction_type,
    )
    observed_at = datetime.now(UTC)
    cards_found = failures = duplicates = 0
    unique: dict[tuple[str, str], InventorySeed] = {}
    for path in paths:
        result = parser.parse_file(path, observed_at=observed_at)
        cards_found += result.cards_found
        failures += result.failures
        duplicates += result.duplicates
        for seed in result.seeds:
            identity = (seed.listing.source, seed.listing.source_listing_id)
            if identity in unique:
                duplicates += 1
            else:
                unique[identity] = seed
    seeds = list(unique.values())

    created = updated = 0
    summary = None
    if not arguments.preview:
        try:
            with delivery_lock():
                engine = create_database_engine()
                try:
                    initialize_database(engine)
                    repository = ListingRepository(
                        sessionmaker(engine, expire_on_commit=False)
                    )
                    summary = InventoryService(
                        repository,
                        HardFilterEngine(
                            load_search_profile("config/search_profile.yaml")
                        ),
                    ).import_seeds(seeds)
                    created, updated = summary.created, summary.updated
                finally:
                    engine.dispose()
        except OSError:
            print("Another run is already active; retry import after it completes.")
            return 1

    print(f"HTML files processed: {len(paths)}")
    print(f"Listing cards found: {cards_found}")
    print(f"Unique listings parsed: {len(seeds)}")
    print(f"New seeded listings: {created}")
    print(f"Existing listings updated: {updated}")
    print(f"Duplicates skipped/merged: {duplicates}")
    print(f"Parse failures: {failures}")
    if summary is not None:
        print(f"MATCH: {summary.filter_counts[FilterDecision.MATCH]}")
        print(f"REVIEW: {summary.filter_counts[FilterDecision.REVIEW]}")
        print(f"REJECT: {summary.filter_counts[FilterDecision.REJECT]}")
        print(f"Shortlisted: {summary.shortlisted}")
    if arguments.preview:
        for seed in seeds[:5]:
            listing = seed.listing
            print(
                f"- {listing.source_listing_id} | {listing.title} | "
                f"{listing.price_pln:,} PLN | {listing.area_m2:g} m² | "
                f"{listing.city}"
            )
    return 0


def _parse_arguments(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--file", action="append", type=Path)
    inputs.add_argument("--directory", type=Path)
    parser.add_argument("--preview", action="store_true")
    parser.add_argument("--property-type", choices=[item.value for item in PropertyType])
    parser.add_argument("--transaction-type", choices=["sale"])
    return parser.parse_args(argv)


def _input_paths(arguments: argparse.Namespace) -> list[Path]:
    if arguments.file:
        paths = arguments.file
    else:
        if not arguments.directory.is_dir():
            raise SystemExit(f"Directory does not exist: {arguments.directory}")
        paths = sorted(
            path
            for path in arguments.directory.iterdir()
            if path.is_file() and path.suffix.casefold() in {".html", ".htm"}
        )
    if not paths:
        raise SystemExit("No HTML input files were found.")
    missing = [path for path in paths if not path.is_file()]
    if missing:
        raise SystemExit(f"HTML file does not exist: {missing[0]}")
    return paths


if __name__ == "__main__":
    raise SystemExit(main())
