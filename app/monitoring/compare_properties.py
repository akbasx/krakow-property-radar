"""Read-only head-to-head comparison of known buyer-ranking candidates."""

import argparse
import sys
from pathlib import Path

from sqlalchemy.orm import sessionmaker

from app.config_loader import load_search_profile
from app.database import ListingRepository, create_database_engine
from app.recommendations.buyer_comparison import format_property_comparison
from app.recommendations.followup import BuyerFollowupService
from app.recommendations.service import RecommendationService, RecommendationSettings
from app.recommendations.viewing import BuyerViewingEvaluationService


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("listing_ids", nargs="+", type=int, metavar="DB_ID")
    arguments = parser.parse_args(argv)
    if len(arguments.listing_ids) < 2:
        parser.error("provide at least two DB IDs")
    if len(set(arguments.listing_ids)) != len(arguments.listing_ids):
        parser.error("DB IDs must be distinct")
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
        by_id = {
            candidate.database_id: candidate
            for candidate in service.buyer_ranking_candidates(limit=10_000)
        }
        missing = [str(value) for value in arguments.listing_ids if value not in by_id]
        if missing:
            parser.error("No current buyer candidate for DB ID(s): " + ", ".join(missing))
        selected = [by_id[value] for value in arguments.listing_ids]
        ids = [candidate.database_id for candidate in selected]
        followups = BuyerFollowupService(repository.session_factory).get_many(ids)
        evaluations = BuyerViewingEvaluationService(repository.session_factory).get_many(ids)
        print(
            format_property_comparison(
                selected,
                followups_by_listing_id=followups,
                evaluations_by_listing_id=evaluations,
            )
        )
        return 0
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
