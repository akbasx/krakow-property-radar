"""Disposable Buyer Criteria V2 evaluation; production is opened read-only only."""

import argparse
import json
import sqlite3
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path
from statistics import mean, median
from unittest.mock import patch

from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.config_loader import load_search_profile
from app.database import (
    ListingRepository,
    create_database_engine,
    initialize_database,
)
from app.database.conversion import record_to_listing
from app.database.models import ListingRecord
from app.manual_enrichment import apply_manual_facts
from app.recommendations.formatter import format_top20_candidate
from app.recommendations.service import (
    RecommendationService,
    RecommendationSettings,
    _manual_facts_by_id,
    _representative_listing_ids,
)
from app.telegram.top20 import html_units


def evaluate(snapshot, *, now=None):
    """Migrate only the copy and compare identical inventory/settings/time."""
    now = now or datetime.now(UTC)
    engine = create_database_engine(f"sqlite:///{Path(snapshot).as_posix()}")
    try:
        initialize_database(engine)
        repository = ListingRepository(sessionmaker(engine, expire_on_commit=False))
        service = RecommendationService(
            repository, load_search_profile("config/search_profile.yaml"),
            RecommendationSettings.from_environment(),
        )
        with patch("app.normalize.buyer_criteria.extract_buyer_criteria", return_value=({}, ())):
            with patch("app.scoring.buyer_assessment.secondary_effect", return_value=(0, (), ())):
                before = service.buyer_ranking_candidates(limit=100_000, now=now)
        after = service.buyer_ranking_candidates(limit=100_000, now=now)
        coverage = defaultdict(Counter)
        with repository.session_factory() as session:
            records = session.scalars(select(ListingRecord)).all()
            targets = {}
            _representative_listing_ids(session, records, targets=targets)
            manual = _manual_facts_by_id(session)
            for record in records:
                home = apply_manual_facts(
                    record_to_listing(record), manual.get(targets.get(record.id, record.id))
                )
                counts = coverage[home.source]
                counts["total"] += 1
                counts["admin_fee"] += home.admin_fee_pln_month is not None
                counts["floor"] += home.floor is not None
                counts["elevator"] += home.elevator is not None
                counts["floor_and_elevator"] += home.floor is not None and home.elevator is not None
                counts["transport"] += any(getattr(home, f"{mode}_{unit}") is not None
                                           for mode in ("tram", "rail", "bus")
                                           for unit in ("meters", "minutes"))
                counts["ownership"] += home.ownership_type not in {None, "unknown"}
                counts["building"] += home.building_condition not in {None, "unknown"}
        def rows(candidates):
            return [{
                "rank": rank, "id": c.database_id, "source": c.listing.source,
                "score": c.buyer_assessment.ranking_score,
                "title": c.listing.title,
                "secondary_facts": {
                    name: getattr(c.listing, name) for name in (
                        "admin_fee_pln_month", "floor", "elevator", "tram_meters",
                        "tram_minutes", "rail_meters", "rail_minutes", "bus_meters",
                        "bus_minutes", "ownership_type", "building_condition",
                    ) if getattr(c.listing, name) is not None
                },
            } for rank, c in enumerate(candidates, 1)]
        old, new = rows(before), rows(after)
        old_by_id = {row["id"]: row for row in old}
        changes = [{
            "id": row["id"], "source": row["source"],
            "before_rank": old_by_id[row["id"]]["rank"], "after_rank": row["rank"],
            "before_score": old_by_id[row["id"]]["score"], "after_score": row["score"],
            "facts": row["secondary_facts"],
        } for row in new if row["id"] in old_by_id and (
            (min(row["rank"], old_by_id[row["id"]]["rank"]) <= 100
             and abs(row["rank"] - old_by_id[row["id"]]["rank"]) >= 5)
            or row["score"] != old_by_id[row["id"]]["score"]
        )]
        def distribution(candidates):
            scores = [c.buyer_assessment.ranking_score for c in candidates]
            return {"count": len(scores), "mean": round(mean(scores), 2) if scores else 0,
                    "median": median(scores) if scores else 0,
                    "bands": dict(Counter((s // 10) * 10 for s in scores))}
        cards = [format_top20_candidate(c, rank=i, total=min(20, len(after)))
                 for i, c in enumerate(after[:20], 1)]
        return {
            "generated_at": now.isoformat(), "snapshot": str(snapshot),
            "baseline": "63194d0 backbone, text secondary extraction and effects disabled",
            "before_top20": old[:20], "after_top20": new[:20],
            "source_distribution": {
                str(n): {"before": dict(Counter(c.listing.source for c in before[:n])),
                         "after": dict(Counter(c.listing.source for c in after[:n]))}
                for n in (20, 50, 100)
            },
            "score_distribution": {"before": distribution(before), "after": distribution(after)},
            "coverage": dict(coverage), "meaningful_changes": changes,
            "top20_entered": sorted({r["id"] for r in new[:20]} - {r["id"] for r in old[:20]}),
            "top20_exited": sorted({r["id"] for r in old[:20]} - {r["id"] for r in new[:20]}),
            "max_card_html_units": max(map(html_units, cards), default=0),
        }
    finally:
        engine.dispose()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, default=Path("data/property_radar.db"))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    args.output.mkdir(parents=True, exist_ok=True)
    snapshot = args.output / "snapshot.db"
    if snapshot.exists():
        parser.error("Use a fresh output directory; refusing to overwrite a snapshot")
    source = sqlite3.connect(args.database.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        with sqlite3.connect(snapshot) as target:
            source.backup(target)
    finally:
        source.close()
    report = evaluate(snapshot)
    (args.output / "evaluation.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    summary = {key: report[key] for key in (
        "source_distribution", "score_distribution", "coverage", "meaningful_changes",
        "top20_entered", "top20_exited", "max_card_html_units",
    )}
    summary["meaningful_changes"] = report["meaningful_changes"][:10]
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
