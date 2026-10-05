"""Offline Telegram V2 launch preview. There is intentionally no send/reset command."""

import argparse
import hashlib
import json
import sys
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import URL, inspect, select
from sqlalchemy.orm import sessionmaker

from app.config_loader import load_search_profile
from app.database import ListingRepository, create_database_engine
from app.database.models import (
    BuyerDecisionRecord,
    BuyerPropertyFollowup,
    ListingRecord,
    PropertyClusterMember,
)
from app.deduplication import ListingSnapshot, select_representative
from app.deduplication.cross_source import completeness_score
from app.recommendations.formatter import format_recommendation
from app.recommendations.service import RecommendationService
from app.telegram.presentation import canonical_listing_url, source_label


def select_top_n(service, candidates, clusters, *, limit=20):
    """Score-first representatives; reuse existing completeness/freshness/ID ties.

    Only confirmed memberships belong in ``clusters``. POSSIBLE relationships
    never enter this map. This proposed launch policy requires product approval.
    """
    if not 1 <= limit <= 20:
        raise ValueError("Launch limit must be between 1 and 20.")
    groups = {}
    for candidate in candidates:
        key = (
            ("cluster", clusters[candidate.database_id])
            if candidate.database_id in clusters
            else ("listing", candidate.database_id)
        )
        groups.setdefault(key, []).append(candidate)
    winners, suppressed = [], []
    for members in groups.values():
        priority = min(service.buyer_priority(item) for item in members)
        tied = [item for item in members if service.buyer_priority(item) == priority]
        linked = [item for item in tied if canonical_listing_url(item.listing.url)]
        pool = linked or tied
        representative = select_representative(
            [ListingSnapshot(item.database_id, item.listing, item.last_seen) for item in pool]
        )
        winner = next(item for item in pool if item.database_id == representative.database_id)
        winners.append(winner)
        for item in members:
            if item.database_id != winner.database_id:
                if service.buyer_priority(item) != priority:
                    reason = "lower existing buyer priority"
                elif linked and not canonical_listing_url(item.listing.url):
                    reason = "equivalent scores; no locally usable URL"
                elif completeness_score(item.listing) != completeness_score(winner.listing):
                    reason = "equivalent scores/link usability; less complete effective facts"
                elif item.last_seen != winner.last_seen:
                    reason = "equivalent scores/link/completeness; older observation"
                else:
                    reason = "equivalent scores/link/completeness/recency; higher stable DB ID"
                suppressed.append(
                    {
                        "listing_id": item.database_id,
                        "representative_id": winner.database_id,
                        "cluster_id": clusters[item.database_id],
                        "reason": reason,
                        "alternative_buyer_priority": list(service.buyer_priority(item)),
                        "representative_buyer_priority": list(service.buyer_priority(winner)),
                        "alternative_completeness": completeness_score(item.listing),
                        "representative_completeness": completeness_score(winner.listing),
                    }
                )
    return service.order_candidates(winners)[:limit], sorted(
        suppressed, key=lambda item: item["listing_id"]
    )


def build_preview(database, profile_path, *, as_of, limit=20):
    """Open an explicit existing SQLite file read-only in one consistent transaction."""
    if as_of.tzinfo is None:
        raise ValueError("--as-of must include a timezone.")
    if not 1 <= limit <= 20:
        raise ValueError("Launch limit must be between 1 and 20.")
    path = Path(database).resolve(strict=True)
    if not path.is_file():
        raise ValueError("--database must be an existing SQLite file.")
    profile = load_search_profile(profile_path)
    url = URL.create("sqlite", database=path.as_uri(), query={"mode": "ro", "uri": "true"})
    engine = create_database_engine(url)
    try:
        with engine.connect() as connection:
            connection.exec_driver_sql("PRAGMA query_only=ON")
            connection.exec_driver_sql("BEGIN")
            tables = set(inspect(connection).get_table_names())
            columns = {item["name"] for item in inspect(connection).get_columns("listings")}
            required = set(ListingRecord.__table__.columns.keys())
            if required - columns:
                raise ValueError("Incompatible inventory schema; preview never runs migrations.")
            repository = ListingRepository(
                sessionmaker(bind=connection, expire_on_commit=False, autoflush=False)
            )
            service = RecommendationService(repository, profile)
            excluded = []
            as_of = as_of.astimezone(UTC)
            candidates = service.launch_inventory_candidates(now=as_of, excluded=excluded)
            with repository.session_factory() as session:
                memberships = (
                    session.scalars(select(PropertyClusterMember)).all()
                    if ("property_cluster_members" in tables)
                    else []
                )
                clusters = {
                    item.listing_id: item.cluster_id
                    for item in memberships
                    if item.match_type in {"EXACT", "PROBABLE"}
                }
                followups = (
                    session.scalars(select(BuyerPropertyFollowup)).all()
                    if ("buyer_property_followups" in tables)
                    else []
                )
                decisions = (
                    session.scalars(select(BuyerDecisionRecord)).all()
                    if ("buyer_decisions" in tables)
                    else []
                )
                inventory_count = len(session.scalars(select(ListingRecord.id)).all())
            states = {}
            eligible = []
            blockers = [
                f"Invalid/unassessable inventory DB {item['listing_id']}: {item['reason']}"
                for item in excluded
                if item["reason"] != "hard_filter_reject"
            ]
            for candidate in candidates:
                identity = clusters.get(candidate.database_id)
                matching = [
                    item
                    for item in followups
                    if (
                        item.listing_id == candidate.database_id
                        or (
                            identity is not None
                            and (
                                item.cluster_id == identity
                                or clusters.get(item.listing_id) == identity
                            )
                        )
                    )
                ]
                if len(matching) > 1:
                    blockers.append(f"Ambiguous follow-ups for DB {candidate.database_id}")
                    excluded.append(
                        {"listing_id": candidate.database_id, "reason": "ambiguous_followups"}
                    )
                    continue
                state = matching[0] if matching else None
                states[candidate.database_id] = state
                reason = None
                if candidate.last_seen > as_of:
                    reason = "future_last_seen"
                elif state is not None and state.status == "REJECTED":
                    reason = "legacy_buyer_reject"
                elif not candidate.buyer_assessment.useful_candidate:
                    reason = "low_priority"
                if reason:
                    excluded.append({"listing_id": candidate.database_id, "reason": reason})
                else:
                    eligible.append(candidate)
            selected, suppressed = select_top_n(service, eligible, clusters, limit=limit)
            selected_ids = {item.database_id for item in selected}
            suppressed_ids = {item["listing_id"] for item in suppressed}
            excluded.extend(
                {"listing_id": item.database_id, "reason": "outside_top_n"}
                for item in eligible
                if item.database_id not in (selected_ids | suppressed_ids)
            )
            presentation = []
            for rank, item in enumerate(selected, 1):
                listing = item.listing
                cluster_id = clusters.get(item.database_id)
                cluster_size = (
                    sum(value == cluster_id for value in clusters.values())
                    if (cluster_id is not None)
                    else 1
                )
                item = replace(
                    item,
                    inventory_rank=rank,
                    inventory_total=len(eligible),
                    confirmed_cluster_size=cluster_size,
                )
                state = states[item.database_id]
                choices = [
                    row.decision
                    for row in decisions
                    if state is not None and row.followup_id == state.id
                ]
                warnings = ["Availability and URL reachability require manual verification."]
                if not canonical_listing_url(listing.url):
                    blockers.append(f"Missing usable URL for DB {item.database_id}")
                if item.last_seen < as_of - timedelta(days=service.settings.max_age_days):
                    warnings.append("Stale observation: launch freshness acceptance required.")
                if listing.has_parking is None:
                    warnings.append("Parking unknown; final parking gate requires review.")
                if "REJECTED" in choices:
                    warnings.append(
                        "Personal rejection exists; Shared Buyer has no automatic veto."
                    )
                presentation.append(
                    {
                        "rank": rank,
                        "listing_id": item.database_id,
                        "cluster_id": cluster_id,
                        "cluster_size": cluster_size,
                        "source": source_label(listing.source),
                        "listing": listing.model_dump(mode="json"),
                        "buyer_assessment": asdict(item.buyer_assessment),
                        "opportunity_score": item.opportunity.score,
                        "market_context": asdict(item.market_context)
                        if item.market_context
                        else None,
                        "why_selected": list(item.buyer_assessment.positives),
                        "followup_status": state.status if state else "NEW",
                        "personal_decisions": sorted(choices),
                        "warnings": warnings,
                        "telegram_html": format_recommendation(item),
                        "controls": (
                            "Resolve durable follow-up and configured buyer keyboard at launch; "
                            "no environment settings or credentials loaded by this preview."
                        ),
                    }
                )
            return {
                "contract": "telegram-v2-preview-v1",
                "launch_ready": False,
                "as_of": as_of.isoformat(),
                "database": str(path),
                "profile_sha256": hashlib.sha256(Path(profile_path).read_bytes()).hexdigest(),
                "profile": profile.model_dump(mode="json"),
                "benchmark_settings": "existing defaults; no environment override",
                "inventory_count": inventory_count,
                "eligible_source_count": len(eligible),
                "selected": presentation,
                "suppressed_duplicates": suppressed,
                "excluded": sorted(excluded, key=lambda row: row["listing_id"]),
                "blockers": sorted(set(blockers)),
                "pending_approval": [
                    "final integrated ranking/criteria/calibration",
                    "score-first launch representative rule",
                    "state preservation and Telegram cleanup policy",
                    "Shared Buyer activation and personal-reject policy",
                ],
            }
    finally:
        engine.dispose()


def format_markdown(preview):
    lines = [
        "# Telegram V2 launch preview",
        "",
        "READ ONLY — launch readiness is not certified.",
        "",
        f"As of: {preview['as_of']}",
        f"Inventory: {preview['inventory_count']}; selected: {len(preview['selected'])}",
    ]
    for item in preview["selected"]:
        lines.extend(
            [
                "",
                f"## #{item['rank']} — DB {item['listing_id']}",
                "",
                f"Cluster: {item['cluster_id']}; source: {item['source']}",
                f"Why: {'; '.join(item['why_selected']) or 'Existing buyer ranking'}",
                f"Warnings: {'; '.join(item['warnings'])}",
                "",
                "Expected Telegram HTML (current formatter):",
                "",
                item["telegram_html"],
            ]
        )
    for label, key in [
        ("Duplicate decisions", "suppressed_duplicates"),
        ("Excluded", "excluded"),
        ("Blockers", "blockers"),
        ("Approval required", "pending_approval"),
    ]:
        lines.extend(
            [
                "",
                f"## {label}",
                "",
                "```json",
                json.dumps(preview[key], ensure_ascii=False, indent=2),
                "```",
            ]
        )
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["preview"])
    parser.add_argument("--database", required=True)
    parser.add_argument("--profile", required=True)
    parser.add_argument("--as-of", required=True, help="ISO-8601 timestamp with timezone")
    parser.add_argument("--limit", type=int, default=20)
    parser.add_argument("--format", choices=["json", "markdown"], default="json")
    args = parser.parse_args(argv)
    try:
        preview = build_preview(
            args.database, args.profile, as_of=datetime.fromisoformat(args.as_of), limit=args.limit
        )
    except (OSError, ValueError) as error:
        parser.error(str(error))
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    print(
        json.dumps(preview, ensure_ascii=False, indent=2, default=str)
        if args.format == "json"
        else format_markdown(preview)
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
