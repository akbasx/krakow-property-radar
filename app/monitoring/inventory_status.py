"""Show known inventory and current-profile eligibility without network access."""

import sys
from pathlib import Path

from sqlalchemy.orm import sessionmaker

from app.config_loader import load_search_profile
from app.database import ListingRepository, create_database_engine
from app.filters import FilterDecision, HardFilterEngine
from app.inventory.status import calculate_inventory_status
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
        settings = RecommendationSettings.from_environment()
        status = calculate_inventory_status(
            repository,
            HardFilterEngine(load_search_profile("config/search_profile.yaml")),
            max_age_days=settings.max_age_days,
        )
    finally:
        engine.dispose()
    print(f"Known inventory: {status.known}")
    print(f"Recently seen (last {settings.max_age_days} days): {status.recently_seen}")
    print(f"Seeded inventory: {status.seeded}")
    print(f"Monitored listings: {status.monitored}")
    print(f"MATCH: {status.filter_counts[FilterDecision.MATCH]}")
    print(f"REVIEW: {status.filter_counts[FilterDecision.REVIEW]}")
    print(f"REJECT: {status.filter_counts[FilterDecision.REJECT]}")
    print(f"Shortlisted: {status.shortlisted}")
    print(f"Highly recommended: {status.highly_recommended}")
    print(f"Worth reviewing: {status.worth_reviewing}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
