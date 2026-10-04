"""Manage personal buyer follow-up for known property candidates.

Read-only commands: ``list`` and ``show``. Mutating commands: ``set-status``,
``note``, ``reject``, and ``book-viewing``.
"""

import argparse
import sys
from datetime import datetime
from pathlib import Path

from sqlalchemy.orm import sessionmaker

from app.config_loader import load_search_profile
from app.database import ListingRepository, create_database_engine, initialize_database
from app.recommendations.buyer_comparison import follow_up_questions
from app.recommendations.decisions import BuyerDecision, BuyerDecisionService, format_decisions
from app.recommendations.followup import (
    BuyerFollowupService,
    FollowupStatus,
    parse_warsaw_viewing,
)
from app.recommendations.service import RecommendationService, RecommendationSettings
from app.telegram.settings import BuyerSettings

_DATABASE_PATH = Path("data/property_radar.db")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    list_parser = subparsers.add_parser("list", help="List current candidates and follow-up state.")
    list_parser.add_argument("--include-rejected", action="store_true")
    list_parser.add_argument(
        "--status", action="append", choices=[item.value for item in FollowupStatus]
    )
    show_parser = subparsers.add_parser("show", help="Show one candidate and its follow-up state.")
    show_parser.add_argument("listing_id", type=int, metavar="DB_ID")
    status_parser = subparsers.add_parser("set-status", help="Set buyer follow-up status.")
    status_parser.add_argument("listing_id", type=int, metavar="DB_ID")
    status_parser.add_argument("status", choices=[item.value for item in FollowupStatus])
    status_parser.add_argument("--user-id", type=int, help="Buyer identity for a personal choice.")
    status_parser.add_argument(
        "--force",
        action="store_true",
        help="Explicitly override normal transition rules.",
    )
    note_parser = subparsers.add_parser("note", help="Append an exact buyer note.")
    note_parser.add_argument("listing_id", type=int, metavar="DB_ID")
    note_parser.add_argument("note")
    reject_parser = subparsers.add_parser(
        "reject", help="Reject a candidate and append the reason."
    )
    reject_parser.add_argument("listing_id", type=int, metavar="DB_ID")
    reject_parser.add_argument("reason")
    reject_parser.add_argument("--user-id", type=int, help="Reject only for this buyer.")
    viewing_parser = subparsers.add_parser(
        "book-viewing", help="Book a viewing in Europe/Warsaw time."
    )
    viewing_parser.add_argument("listing_id", type=int, metavar="DB_ID")
    viewing_parser.add_argument("when", help="YYYY-MM-DD HH:MM")
    viewing_parser.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    path = _DATABASE_PATH.resolve()
    if not path.is_file():
        print("No known inventory. Run an authorized import or monitoring first.")
        return 0
    if args.command in {"list", "show"}:
        return _read_only(args, path)
    return _mutate(args, path)


def _read_only(args, path: Path) -> int:
    engine = create_database_engine(f"sqlite:///file:{path.as_posix()}?mode=ro&uri=true")
    try:
        repository = ListingRepository(sessionmaker(engine, expire_on_commit=False))
        candidates = _candidates(repository)
        followups = BuyerFollowupService(repository.session_factory)
        if args.command == "list":
            _print_list(candidates, followups, args.status, args.include_rejected)
            return 0
        candidate = next((item for item in candidates if item.database_id == args.listing_id), None)
        if candidate is None:
            print(f"No current buyer candidate for DB ID: {args.listing_id}", file=sys.stderr)
            return 2
        _print_show(candidate, followups.get(args.listing_id))
        return 0
    finally:
        engine.dispose()


def _mutate(args, path: Path) -> int:
    engine = create_database_engine(f"sqlite:///{path.as_posix()}")
    try:
        initialize_database(engine)
        service = BuyerFollowupService(sessionmaker(engine, expire_on_commit=False))
        personal_status = (
            args.status
            if args.command == "set-status"
            else ("REJECTED" if args.command == "reject" else None)
        )
        if personal_status in {"FAVORITE", "REJECTED", "NEEDS_INFO"} and args.user_id is not None:
            buyers = BuyerSettings.from_environment()
            decisions = BuyerDecisionService(
                service.session_factory, buyers.require_allowed_user_ids()
            )
            decision = BuyerDecision(
                "INTERESTED" if personal_status == "FAVORITE" else personal_status
            )
            snapshot = decisions.set_decision(args.listing_id, args.user_id, decision)
            if args.command == "reject":
                service.add_note(args.listing_id, args.reason)
            print(f"DB {snapshot.listing_id}")
            print(format_decisions(snapshot, dict(buyers.display_labels)))
            return 0
        if args.command == "set-status":
            snapshot = service.set_status(
                args.listing_id, FollowupStatus(args.status), force=args.force
            )
        elif args.command == "note":
            snapshot = service.add_note(args.listing_id, args.note)
        elif args.command == "reject":
            snapshot = service.set_status(args.listing_id, FollowupStatus.REJECTED)
            snapshot = service.add_note(args.listing_id, args.reason)
        else:
            snapshot = service.book_viewing(
                args.listing_id, _parse_viewing(args.when), force=args.force
            )
        print(_snapshot_summary(snapshot))
        return 0
    except (LookupError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 2
    finally:
        engine.dispose()


def _candidates(repository):
    service = RecommendationService(
        repository,
        load_search_profile("config/search_profile.yaml"),
        RecommendationSettings.from_environment(),
    )
    return service.buyer_ranking_candidates(limit=10_000)


def _print_list(candidates, service, statuses, include_rejected: bool) -> None:
    values = set(statuses or ())
    rows = []
    for candidate in candidates:
        if candidate.buyer_assessment is None:
            continue
        snapshot = service.get(candidate.database_id)
        status = snapshot.status.value
        if status == FollowupStatus.REJECTED.value and not include_rejected:
            continue
        if values and status not in values:
            continue
        rows.append((candidate, snapshot))
    rows.sort(key=lambda item: _status_priority(item[1].status))
    print("=== BUYER FOLLOW-UP ===")
    if not rows:
        print("No current candidates match this follow-up filter.")
        return
    for candidate, snapshot in rows:
        listing = candidate.listing
        assessment = candidate.buyer_assessment
        assert assessment is not None
        print(
            f"DB {candidate.database_id} | {snapshot.status.value} | "
            f"{assessment.recommendation_class.value} | {listing.city} | {listing.price_pln:,} PLN"
        )
        print(f"  {listing.title}")
        if snapshot.latest_note:
            print(f"  Latest note: {snapshot.latest_note}")


def _print_show(candidate, snapshot) -> None:
    listing = candidate.listing
    assessment = candidate.buyer_assessment
    assert assessment is not None
    print("=== BUYER FOLLOW-UP ===")
    print(f"DB {candidate.database_id}: {listing.title}")
    print(f"Status: {snapshot.status.value}")
    print(f"Known: {listing.price_pln:,} PLN | {listing.area_m2:g} m² | {listing.rooms} rooms")
    print(
        "Known facts: "
        f"parking={_value(listing.has_parking)}, year={_value(listing.construction_year)}, "
        f"condition={assessment.detected_condition.value}"
    )
    print("Questions to resolve:")
    questions = follow_up_questions(candidate)
    for question in questions or ("None from available facts.",):
        print(f"- {question}")
    if snapshot.status is FollowupStatus.VIEWING_BOOKED:
        print("Viewing preparation:")
        print(f"- Market context: {candidate.market_context or 'unavailable'}")
        print(
            "- Verify: " + ("; ".join(questions) if questions else "no unresolved material facts")
        )
    print("Buyer notes:")
    for note in snapshot.notes or ("None.",):
        print(f"- {note}")


def _parse_viewing(value: str) -> datetime:
    return parse_warsaw_viewing(value)


def _status_priority(status: FollowupStatus) -> int:
    return {FollowupStatus.FAVORITE: 0, FollowupStatus.VIEWING_BOOKED: 1}.get(status, 2)


def _snapshot_summary(snapshot) -> str:
    result = f"DB {snapshot.listing_id} follow-up: {snapshot.status.value}"
    if snapshot.viewing_at:
        result += f" | viewing: {snapshot.viewing_at.isoformat()}"
    return result


def _value(value) -> str:
    if value is None:
        return "unknown"
    return str(value)


if __name__ == "__main__":
    raise SystemExit(main())
