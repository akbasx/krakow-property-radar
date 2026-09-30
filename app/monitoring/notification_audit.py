"""Read-only audit of current versus selective Telegram eligibility."""

import argparse
import sys
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.config_loader import load_search_profile
from app.database import ListingRepository, create_database_engine
from app.database.conversion import record_to_listing
from app.database.models import ListingRecord, PropertyClusterMember
from app.events import detect_listing_event
from app.filters import FilterDecision, HardFilterEngine
from app.manual_enrichment import effective_listing
from app.monitoring.market_benchmark import build_market_context_service
from app.monitoring.service import MonitoringResult
from app.scoring import (
    BuyerAssessmentService,
    OpportunityScorer,
    RecommendationClass,
)
from app.telegram.policy import NotificationPolicy

_EXAMPLE_IDS = (
    110, 97, 1309, 1179, 1308, 1254, 61, 1196, 1310, 1293, 93, 100, 1318
)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=30)
    args = parser.parse_args(argv)
    if args.limit <= 0:
        parser.error("--limit must be positive.")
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
        filter_engine = HardFilterEngine(profile)
        scorer = OpportunityScorer(profile)
        assessor = BuyerAssessmentService(profile)
        policy = NotificationPolicy(profile)
        market = build_market_context_service(repository)
        with repository.session_factory() as session:
            records = session.scalars(
                select(ListingRecord).order_by(ListingRecord.last_seen_at.desc())
            ).all()
            memberships = dict(
                session.execute(
                    select(PropertyClusterMember.listing_id, PropertyClusterMember.cluster_id)
                ).all()
            )
            cluster_sources: dict[int, set[str]] = {}
            for record in records:
                cluster_id = memberships.get(record.id)
                if cluster_id is not None:
                    cluster_sources.setdefault(cluster_id, set()).add(record.source)

            evaluated = []
            for record in records:
                listing = effective_listing(session, record, record_to_listing(record))
                filtered = filter_engine.evaluate(listing)
                if filtered.decision is FilterDecision.REJECT:
                    evaluated.append((record, listing, None, None, None, False))
                    continue
                opportunity = scorer.score(listing, filtered)
                context = market.evaluate(listing, listing_id=record.id)
                assessment = assessor.assess(listing, filtered, opportunity, context)
                cross_source = len(
                    cluster_sources.get(memberships.get(record.id), set())
                ) > 1 if record.id in memberships else False
                result = MonitoringResult(
                    listing=listing,
                    filter_result=filtered,
                    listing_event=detect_listing_event(listing),
                    persistence_skipped=False,
                    persistence_skip_reason=None,
                    opportunity_score=opportunity,
                    cross_source_duplicate=cross_source,
                    market_context=context,
                )
                new_decision = policy.evaluate(result)
                old_eligible = (
                    filtered.decision in {FilterDecision.MATCH, FilterDecision.REVIEW}
                    and not cross_source
                    and assessment.recommendation_class
                    is not RecommendationClass.LOW_PRIORITY
                )
                evaluated.append(
                    (record, listing, assessment, new_decision, old_eligible, True)
                )

        selected = _select_rows(evaluated, args.limit)
        print("READ-ONLY notification eligibility audit (simulated eligible NEW event)")
        print("DB | TIER | SCORE | READINESS | CONFIDENCE | LOCATION | BEFORE | AFTER | REASON")
        for record, listing, assessment, decision, old_eligible, _ in selected:
            if assessment is None:
                print(
                    f"{record.id} | REJECTED | — | — | — | — | NO | NO | "
                    "rejected by existing hard filters"
                )
                continue
            readiness = _readiness(listing, assessment.detected_condition)
            print(
                f"{record.id} | {assessment.recommendation_class.value} | "
                f"{assessment.ranking_score} | {readiness} | {assessment.confidence.value} | "
                f"{assessment.location_class.value} | "
                f"{'YES' if old_eligible else 'NO'} | "
                f"{'YES' if decision.should_notify else 'NO'} | "
                f"{decision.skipped_reason or 'eligible under selective policy'}"
            )
        return 0
    finally:
        engine.dispose()


def _select_rows(evaluated, limit: int):
    by_id = {row[0].id: row for row in evaluated}
    top_worth = sorted(
        (
            row for row in evaluated
            if row[2] is not None
            and row[2].recommendation_class is RecommendationClass.WORTH_REVIEWING
        ),
        key=lambda row: (row[2].ranking_score, row[0].last_seen_at),
        reverse=True,
    )[:limit]
    selected_ids = {row[0].id for row in top_worth} | set(_EXAMPLE_IDS)
    return sorted(
        (by_id[listing_id] for listing_id in selected_ids if listing_id in by_id),
        key=lambda row: row[0].last_seen_at,
        reverse=True,
    )


def _readiness(listing, condition) -> str:
    if (
        listing.has_parking is None
        or listing.construction_year is None
        or condition.value == "unknown"
        or not _has_trustworthy_street(listing)
    ):
        return "NEEDS_INFO"
    return "READY_TO_CONTACT"


def _has_trustworthy_street(listing) -> bool:
    if not listing.street:
        return False
    street = " ".join(listing.street.split()).casefold()
    title = " ".join(listing.title.split()).casefold()
    return title not in street and not any(
        marker in street
        for marker in ("mieszkan", "apartament", "miejsce parking", "pokoj")
    )


if __name__ == "__main__":
    raise SystemExit(main())
