"""Read-only manual-inventory coverage report."""

import sys
from pathlib import Path

from sqlalchemy.orm import sessionmaker

from app.config_loader import load_search_profile
from app.database import ListingRepository, create_database_engine
from app.inventory.backfill_report import calculate_backfill_coverage, format_backfill_coverage
from app.recommendations.service import RecommendationSettings


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    path = Path("data/property_radar.db").resolve()
    if not path.is_file():
        print("Known inventory: 0")
        return 0
    engine = create_database_engine(f"sqlite:///file:{path.as_posix()}?mode=ro&uri=true")
    try:
        repository = ListingRepository(sessionmaker(engine, expire_on_commit=False))
        report = calculate_backfill_coverage(
            repository,
            load_search_profile("config/search_profile.yaml"),
            RecommendationSettings.from_environment(),
        )
        print(format_backfill_coverage(report))
        return 0
    finally:
        engine.dispose()
