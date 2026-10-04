"""Report personal/shared shortlists and explicitly migrate legacy buyer choices."""

import argparse
import sys
from pathlib import Path

from sqlalchemy.orm import sessionmaker

from app.database import create_database_engine, initialize_database
from app.recommendations.decisions import (
    BuyerDecision,
    BuyerDecisionService,
    DecisionFilter,
    format_decisions,
    migrate_legacy_decisions,
)
from app.telegram.settings import BuyerSettings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, default=Path("data/property_radar.db"))
    commands = parser.add_subparsers(dest="command", required=True)
    migrate = commands.add_parser(
        "migrate", help="Explicitly assign old choices and separate workflow."
    )
    migrate.add_argument("--primary-buyer-id", type=int)
    report = commands.add_parser("list", help="Read-only report over known inventory.")
    report.add_argument("--filter", choices=[f.value for f in DecisionFilter], default="interested")
    report.add_argument("--user-id", type=int)
    show = commands.add_parser("show")
    show.add_argument("listing_id", type=int)
    choose = commands.add_parser("set", help="Set only the specified buyer's personal choice.")
    choose.add_argument("listing_id", type=int)
    choose.add_argument("decision", choices=[d.value for d in BuyerDecision])
    choose.add_argument("--user-id", type=int, required=True)
    args = parser.parse_args(argv)
    path = args.database.resolve()
    if not path.is_file():
        print("No known inventory. Run an authorized import or monitoring first.")
        return 0
    engine = None
    try:
        settings = BuyerSettings.from_environment()
        buyers = settings.require_allowed_user_ids()
        if args.command == "migrate":
            primary = args.primary_buyer_id or settings.primary_buyer_id
            if args.primary_buyer_id is not None and args.primary_buyer_id not in buyers:
                raise ValueError("Primary buyer must be configured as an allowed buyer.")
            engine = create_database_engine(f"sqlite:///{path.as_posix()}")
            initialize_database(engine)
            count = migrate_legacy_decisions(sessionmaker(engine), primary)
            print(f"Shared buyer migration complete: {count} legacy choices assigned.")
            return 0
        url = (
            f"sqlite:///{path.as_posix()}"
            if args.command == "set"
            else f"sqlite:///file:{path.as_posix()}?mode=ro&uri=true"
        )
        engine = create_database_engine(url)
        service = BuyerDecisionService(sessionmaker(engine, expire_on_commit=False), buyers)
        service.require_ready()
        if args.command == "set":
            snapshots = [
                service.set_decision(args.listing_id, args.user_id, BuyerDecision(args.decision))
            ]
        elif args.command == "show":
            snapshots = [service.get(args.listing_id)]
        else:
            snapshots = service.query(DecisionFilter(args.filter), user_id=args.user_id)
        for snapshot in snapshots:
            print(f"DB {snapshot.listing_id}")
            print(format_decisions(snapshot, dict(settings.display_labels)))
        if not snapshots:
            print("No properties match this decision filter.")
        return 0
    except (LookupError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 2
    finally:
        if engine is not None:
            engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
