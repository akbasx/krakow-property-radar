"""Read-only location and value-support audit for one local listing."""

import argparse
import sys
from pathlib import Path

from sqlalchemy.orm import sessionmaker

from app.config_loader import load_search_profile
from app.database import ListingRepository, create_database_engine
from app.database.conversion import record_to_listing
from app.database.models import ListingRecord
from app.filters import FilterDecision, HardFilterEngine
from app.location_classification import classify_buyer_location
from app.manual_enrichment import effective_listing
from app.monitoring.market_benchmark import build_market_context_service
from app.scoring import BuyerAssessmentService, OpportunityScorer


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--listing-id", type=int, required=True)
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    path = Path("data/property_radar.db").resolve()
    if not path.is_file():
        parser.error(f"Database not found: {path}")
    url = f"sqlite:///file:{path.as_posix()}?mode=ro&uri=true"
    engine = create_database_engine(url)
    try:
        repository = ListingRepository(sessionmaker(engine, expire_on_commit=False))
        profile_path = Path(__file__).resolve().parents[2] / "config" / "search_profile.yaml"
        profile = load_search_profile(profile_path)
        with repository.session_factory() as session:
            record = session.get(ListingRecord, args.listing_id)
            if record is None:
                parser.error(f"Listing DB {args.listing_id} was not found.")
            listing = effective_listing(session, record, record_to_listing(record))
            filtered = HardFilterEngine(profile).evaluate(listing)
            location = classify_buyer_location(listing.city, profile.location.city)
            market_context = build_market_context_service(repository).evaluate(
                listing, listing_id=record.id
            )
            assessment = None
            opportunity = None
            if filtered.decision is not FilterDecision.REJECT:
                opportunity = OpportunityScorer(profile).score(listing, filtered)
                assessment = BuyerAssessmentService(profile).assess(
                    listing, filtered, opportunity, market_context
                )

        print(f"DB ID: {args.listing_id}")
        print(f"Locality: {location.normalized_locality or 'unknown'}")
        print(f"Location class: {location.category.value}")
        print(f"Distance evidence: {location.evidence}")
        print(f"Location penalty: {location.penalty_points}")
        if assessment is None:
            print("Value compensation: no")
            print(f"Final buyer tier: not ranked ({filtered.decision.value})")
        else:
            print(
                "Value compensation: "
                f"{'yes' if assessment.value_compensation_applied else 'no'}"
            )
            print(f"Final buyer tier: {assessment.recommendation_class.value}")
            print(f"Buyer ranking score: {assessment.ranking_score}/100")
            print(f"Opportunity tier: {opportunity.tier.value}")
        if market_context is None:
            print("Market evidence: unavailable")
        else:
            print(
                "Market evidence: "
                f"{market_context.evidence_quality.value}, "
                f"{market_context.relative_label.value}, "
                f"{market_context.benchmark_scope_label}, "
                f"n={market_context.benchmark_sample_size}"
            )
        return 0
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
