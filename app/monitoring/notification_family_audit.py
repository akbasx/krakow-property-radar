"""SELECT-only notification-family audit with simulated NEW events/deliveries."""

import argparse
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy.orm import sessionmaker

from app.config_loader import load_search_profile
from app.database import ListingRepository, create_database_engine
from app.telegram.notification_family import NotificationFamilyService, representative_key
from app.telegram.policy import NotificationPolicy


def audit_families(service, profile, *, days=30):
    """Simulate successful representative delivery in memory; no outbox writes."""

    cutoff = service.now - timedelta(days=days)
    groups = [group for group in service.families if sum(
        service.seen_at[member.database_id] >= cutoff for member in group
    ) >= 2]
    policy = NotificationPolicy(profile)
    rows = []
    for group in groups:
        decisions = {}
        for member in sorted(group, key=representative_key):
            decision = policy.evaluate(service.results[member.database_id])
            before = decision.should_notify and service.seen_at[member.database_id] >= cutoff
            if before:
                decision = service.evaluate(member)
            after = before and decision.should_notify
            if after:
                service.record_success(member)
            decisions[member.database_id] = (
                before, after, decision.skipped_reason or "eligible representative"
            )
        rows.append((group, decisions))
    return rows


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--database", type=Path, default=Path("data/property_radar.db"))
    args = parser.parse_args(argv)
    if args.days <= 0:
        parser.error("--days must be positive")
    path = args.database.resolve()
    if not path.is_file():
        parser.error(f"Database not found: {path}")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    profile = load_search_profile(
        Path(__file__).resolve().parents[2] / "config/search_profile.yaml"
    )
    engine = create_database_engine(f"sqlite:///file:{path.as_posix()}?mode=ro&uri=true")
    try:
        service = NotificationFamilyService(
            ListingRepository(sessionmaker(engine, expire_on_commit=False)), profile,
            now=datetime.now(UTC),
        )
        rows = audit_families(service, profile, days=args.days)
        print("READ-ONLY family audit: simulated NEW events; hypothetical deliveries in memory")
        print("Recent delivery history: successful outbox deliveries in preceding 24 hours")
        representatives, suppressed = [], []
        before_count = involved = 0
        for group, decisions in rows:
            print(f"FAMILY DB{group[0].database_id}: " + ",".join(
                str(member.database_id) for member in group
            ))
            involved += len(group)
            for member in group:
                listing, assessment = member.listing, member.assessment
                before, after, reason = decisions[member.database_id]
                before_count += before
                if after:
                    representatives.append(member.database_id)
                elif before:
                    suppressed.append(member.database_id)
                tier = assessment.recommendation_class.value if assessment else "REJECTED"
                score = assessment.ranking_score if assessment else "—"
                print(
                    f"DB{member.database_id} | {listing.source} | {tier} | {score} | "
                    f"{listing.price_pln} PLN | {listing.area_m2:g} m² | {listing.rooms} rooms | "
                    f"POSSIBLE | BEFORE={'YES' if before else 'NO'} | "
                    f"AFTER={'YES' if after else 'NO'} | {reason}"
                )
                print(f"  Title: {listing.title}")
                print(f"  Location: {(listing.description or '').split(chr(10), 1)[0]}")
                print(
                    f"  floor={listing.floor}, parking={listing.has_parking}, "
                    f"garden={listing.has_garden}, balcony={listing.has_balcony}, "
                    f"terrace={listing.has_terrace}, confirmed_cluster={member.cluster_id}"
                )
        print(
            f"SUMMARY families={len(rows)} listings={involved} before={before_count} "
            f"after={len(representatives)} suppressed={len(suppressed)} "
            f"representatives_retained={len(representatives)}"
        )
        print(f"REPRESENTATIVES {representatives}")
        print(f"SUPPRESSED {suppressed}")
        return 0
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
