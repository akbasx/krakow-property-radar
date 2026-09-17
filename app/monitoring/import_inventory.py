"""Import source-neutral pre-monitoring inventory from JSON or CSV."""

import argparse
import sys
from collections.abc import Sequence

from sqlalchemy.orm import sessionmaker

from app.config_loader import load_search_profile
from app.database import ListingRepository, create_database_engine, initialize_database
from app.filters import FilterDecision, HardFilterEngine
from app.inventory import InventoryService, load_inventory_file
from app.recommendations.lock import delivery_lock


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--file", required=True, help="UTF-8 .json or .csv inventory export")
    arguments = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    try:
        with delivery_lock():
            engine = create_database_engine()
            try:
                initialize_database(engine)
                repository = ListingRepository(sessionmaker(engine, expire_on_commit=False))
                filter_engine = HardFilterEngine(
                    load_search_profile("config/search_profile.yaml")
                )
                summary = InventoryService(repository, filter_engine).import_seeds(
                    load_inventory_file(arguments.file)
                )
            finally:
                engine.dispose()
    except OSError:
        print("Another run is already active; retry import after it completes.")
        return 1

    print(f"Rows read: {summary.rows}")
    print(f"Seed identities created: {summary.created}")
    print(f"Existing identities updated: {summary.updated}")
    print(f"MATCH: {summary.filter_counts[FilterDecision.MATCH]}")
    print(f"REVIEW: {summary.filter_counts[FilterDecision.REVIEW]}")
    print(f"REJECT: {summary.filter_counts[FilterDecision.REJECT]}")
    print(f"Shortlisted: {summary.shortlisted}")
    print(f"Highly recommended: {summary.highly_recommended}")
    print(f"Worth reviewing: {summary.worth_reviewing}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
