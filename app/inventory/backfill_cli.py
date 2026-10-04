"""Import user-saved portal search-result HTML without network access."""

import argparse
import sys
from pathlib import Path

from sqlalchemy.orm import sessionmaker

from app.config_loader import load_search_profile
from app.database import ListingRepository, create_database_engine, initialize_database
from app.filters import FilterDecision, HardFilterEngine
from app.inventory.backfill import (
    KNOWN_SOURCES,
    parse_all_manual_backfill,
    parse_manual_backfill,
)
from app.inventory.service import InventoryService
from app.recommendations.lock import delivery_lock

DEFAULT_ROOT = Path("data/manual_inventory")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--source", choices=KNOWN_SOURCES)
    inputs.add_argument("--all", action="store_true")
    parser.add_argument("--path", type=Path, help="Source directory/file, or --all root directory")
    parser.add_argument(
        "--preview", action="store_true", help="Parse local files without database writes"
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Detailed parser audit and read-only existing-identity comparison; never import",
    )
    parser.add_argument(
        "--skip-db-comparison", action="store_true",
        help="With --dry-run, audit only local HTML without opening any database",
    )
    args = parser.parse_args(argv)
    if args.skip_db_comparison and not args.dry_run:
        parser.error("--skip-db-comparison requires --dry-run")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    if args.all:
        parsed = parse_all_manual_backfill(args.path or DEFAULT_ROOT)
    else:
        parsed = parse_manual_backfill(args.source, args.path or DEFAULT_ROOT / args.source)
    if args.preview or args.dry_run:
        _print_summary(parsed, None)
        if args.dry_run:
            from app.inventory.backfill_audit import print_parser_audit

            conflicts = print_parser_audit(parsed, compare_existing=not args.skip_db_comparison)
            return 2 if conflicts else 0
        return 0
    if parsed.failure_reasons.get("identity_type_conflict", 0):
        print("Identity/type conflict in saved files: no import performed; "
              "review conflicting offers.")
        return 2
    try:
        with delivery_lock():
            engine = create_database_engine()
            try:
                initialize_database(engine)
                repository = ListingRepository(sessionmaker(engine, expire_on_commit=False))
                summary = InventoryService(
                    repository, HardFilterEngine(load_search_profile("config/search_profile.yaml"))
                ).import_seeds(parsed.seeds)
            finally:
                engine.dispose()
    except OSError:
        print("Another run is already active; retry local inventory backfill after it completes.")
        return 1
    _print_summary(parsed, summary)
    return 0


def _print_summary(parsed, summary) -> None:
    print(f"HTML files processed: {parsed.files_processed}")
    print(f"Files skipped after read/parse failure: {parsed.files_failed}")
    print(f"Imported cards: {parsed.cards_found}")
    print(f"Valid listings: {len(parsed.seeds)}")
    print(f"Duplicate cards/files skipped: {parsed.duplicates}")
    print(f"  Within-file duplicate cards: {parsed.within_file_duplicates}")
    print(f"  Across-file duplicate cards: {parsed.across_file_duplicates}")
    unsupported = parsed.failure_reasons.get("unsupported_gratka_offer_identity", 0)
    archived = parsed.failure_reasons.get("archived_listing", 0)
    print(f"Malformed/incomplete cards skipped: {parsed.card_failures - unsupported - archived}")
    if unsupported:
        print(f"Unsupported Gratka /oi/ cards skipped: {unsupported}")
    if archived:
        print(f"Archived listings skipped: {archived}")
    if parsed.failure_reasons:
        print("Skipped-card reasons:")
        for reason, count in sorted(parsed.failure_reasons.items()):
            print(f"  {reason.replace('_', ' ')}: {count}")
    if parsed.unsupported_sources:
        print("Unsupported local HTML sources: " + ", ".join(parsed.unsupported_sources))
    if summary is None:
        print(
            "Preview only: no database rows, events, outbox intents, or Telegram messages created."
        )
        return
    print(f"New inventory records: {summary.created}")
    print(f"Existing records: {summary.updated}")
    print(f"Rejected: {summary.filter_counts[FilterDecision.REJECT]}")
    print(f"Strong candidates: {summary.highly_recommended}")
    print(f"Worth reviewing: {summary.worth_reviewing}")
    print(f"Low priority: {summary.low_priority}")
    print(f"Possible duplicates: {summary.possible_duplicates}")
    print("Telegram: suppressed for manual inventory backfill.")
