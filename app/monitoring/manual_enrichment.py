"""Explicit, local-only buyer verification records; never fetches portal data."""

import argparse
import sys
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import inspect
from sqlalchemy.orm import sessionmaker

from app.database import create_database_engine, initialize_database
from app.database.models import ListingRecord, ManualListingEnrichment
from app.manual_enrichment import MANUAL_FIELD_COLUMNS, parking_status_value, save_manual_facts
from app.models.property_listing import PropertyCondition
from app.normalize.buyer_criteria import CRITERIA_COLUMNS
from app.recommendations.followup import _resolve_target

_DATABASE_PATH = Path("data/property_radar.db")
_PARKING = {"confirmed", "not_available", "unknown"}
_GARDEN_STATUS = {"exclusive_use", "shared", "deeded", "unclear", "unknown"}


def _boolean(value: str) -> bool:
    if value.casefold() not in {"true", "false"}:
        raise argparse.ArgumentTypeError("must be true or false")
    return value.casefold() == "true"


def _year(value: str) -> int:
    year = int(value)
    if not 1900 <= year <= datetime.now(UTC).year + 2:
        raise argparse.ArgumentTypeError("must be between 1900 and two years from now")
    return year


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    show = commands.add_parser("show")
    show.add_argument("listing_id", type=int)
    set_command = commands.add_parser("set")
    set_command.add_argument("listing_id", type=int)
    set_command.add_argument("--parking", choices=sorted(_PARKING))
    set_command.add_argument("--year", type=_year)
    set_command.add_argument("--floor", type=int)
    set_command.add_argument("--elevator", type=_boolean)
    set_command.add_argument("--address")
    set_command.add_argument("--condition", choices=[item.value for item in PropertyCondition])
    set_command.add_argument("--balcony", type=_boolean)
    set_command.add_argument("--terrace", type=_boolean)
    set_command.add_argument("--garden", type=_boolean)
    set_command.add_argument("--garden-legal-status", choices=sorted(_GARDEN_STATUS))
    for field, sql_type in CRITERIA_COLUMNS.items():
        if field == "elevator":
            continue
        choices = None
        if field == "ownership_type":
            choices = ["full_ownership", "cooperative_ownership", "land_register_stated",
                       "other", "requires_review", "unknown"]
        elif field == "building_condition":
            choices = ["renovated", "good", "mixed", "needs_major_work", "unknown"]
        value_type = str if choices else float if sql_type == "FLOAT" else int
        set_command.add_argument("--" + field.replace("_", "-"), type=value_type, choices=choices)
    set_command.add_argument("--total-floors", type=int)
    set_command.add_argument("--notes")
    return parser


def main(argv=None) -> int:
    args = _parser().parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    path = _DATABASE_PATH.resolve()
    if not path.is_file():
        print("No known inventory.")
        return 0
    if args.command == "show":
        return _show(path, args.listing_id)
    return _set(path, args)


def _show(path: Path, listing_id: int) -> int:
    engine = create_database_engine(f"sqlite:///file:{path.as_posix()}?mode=ro&uri=true")
    try:
        with sessionmaker(engine)() as session:
            listing = session.get(ListingRecord, listing_id)
            if listing is None:
                print(f"Listing not found: DB {listing_id}", file=sys.stderr)
                return 2
            target = _resolve_target(session, listing_id)
            manual = None
            if "manual_listing_enrichments" in inspect(session.get_bind()).get_table_names():
                manual = (
                    session.query(ManualListingEnrichment)
                    .filter_by(listing_id=target.listing_id)
                    .one_or_none()
                )
            print(_render(listing, manual))
            return 0
    finally:
        engine.dispose()


def _set(path: Path, args) -> int:
    engine = create_database_engine(f"sqlite:///{path.as_posix()}")
    initialize_database(engine)
    try:
        with sessionmaker(engine).begin() as session:
            listing = session.get(ListingRecord, args.listing_id)
            if listing is None:
                raise LookupError(f"Listing not found: DB {args.listing_id}")
            values = {
                field: getattr(args, field)
                for field in MANUAL_FIELD_COLUMNS
                if getattr(args, field) is not None
            }
            if not values:
                raise ValueError("Provide at least one field to set.")
            save_manual_facts(session, args.listing_id, values, allow_overwrite=True)
        print(f"Manual enrichment saved for DB {args.listing_id}.")
        return 0
    except (LookupError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 2
    finally:
        engine.dispose()


def _render(listing, manual) -> str:
    source = {
        "parking": listing.has_parking,
        "year": listing.construction_year,
        "address": listing.street,
        "condition": listing.condition,
        "floor": listing.floor,
        "elevator": None,
        "balcony": listing.has_balcony,
        "terrace": listing.has_terrace,
        "garden": listing.has_garden,
        "garden legal status": None,
        "notes": None,
    }
    verified = (
        {}
        if manual is None
        else {
            "parking": manual.parking_status,
            "year": manual.construction_year,
            "address": manual.address,
            "condition": manual.condition,
            "floor": manual.floor,
            "elevator": manual.elevator,
            "balcony": manual.balcony,
            "terrace": manual.terrace,
            "garden": manual.garden,
            "garden legal status": manual.garden_legal_status,
            "notes": manual.notes,
        }
    )
    for field in (*CRITERIA_COLUMNS, "total_floors"):
        source[field] = getattr(listing, field, None)
        if manual is not None:
            verified[field] = getattr(manual, field, None)
    effective = {
        key: verified.get(key) if verified.get(key) is not None else value
        for key, value in source.items()
    }
    conflicts = [
        key
        for key, value in verified.items()
        if _conflicts(key, source.get(key), value)
    ]
    rows = [
        f"DB {listing.id}",
        "SOURCE FACTS",
        *(f"{k}: {v if v is not None else 'unknown'}" for k, v in source.items()),
        "MANUAL VERIFIED FACTS",
        *(f"{k}: {v if v is not None else 'unknown'}" for k, v in verified.items()),
        "EFFECTIVE FACTS",
        *(f"{k}: {v if v is not None else 'unknown'}" for k, v in effective.items()),
        "CONFLICTS",
        ", ".join(conflicts) if conflicts else "None",
    ]
    return "\n".join(rows)


def _conflicts(key: str, source_value, manual_value) -> bool:
    """Compare source and manual facts in their shared semantic representation."""

    if key == "parking":
        normalized_manual = parking_status_value(manual_value)
        return (
            source_value is not None
            and normalized_manual is not None
            and source_value is not normalized_manual
        )
    return (
        manual_value is not None
        and source_value is not None
        and manual_value != source_value
    )


if __name__ == "__main__":
    raise SystemExit(main())
