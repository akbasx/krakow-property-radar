"""Record or show structured in-person viewing impressions."""

import argparse
import sys
from pathlib import Path

from sqlalchemy.orm import sessionmaker

from app.database import create_database_engine, initialize_database
from app.recommendations.viewing import (
    BuyerViewingEvaluationService,
    ConditionImpression,
    LayoutQuality,
    LocationImpression,
    NaturalLight,
    NoiseLevel,
    OverallImpression,
    RenovationConcern,
)

_DATABASE_PATH = Path("data/property_radar.db")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    set_parser = subparsers.add_parser("set", help="Create or partially update an evaluation.")
    set_parser.add_argument("listing_id", type=int, metavar="DB_ID")
    set_parser.add_argument("--overall", choices=[item.value for item in OverallImpression])
    set_parser.add_argument("--condition", choices=[item.value for item in ConditionImpression])
    set_parser.add_argument("--location", choices=[item.value for item in LocationImpression])
    set_parser.add_argument("--noise", choices=[item.value for item in NoiseLevel])
    set_parser.add_argument("--light", choices=[item.value for item in NaturalLight])
    set_parser.add_argument("--layout", choices=[item.value for item in LayoutQuality])
    set_parser.add_argument("--renovation", choices=[item.value for item in RenovationConcern])
    show_parser = subparsers.add_parser("show", help="Show one viewing evaluation.")
    show_parser.add_argument("listing_id", type=int, metavar="DB_ID")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    path = _DATABASE_PATH.resolve()
    if not path.is_file():
        print("No known inventory. Run an authorized import or monitoring first.")
        return 0
    if args.command == "show":
        return _show(path, args.listing_id)
    return _set(path, args)


def _show(path: Path, listing_id: int) -> int:
    engine = create_database_engine(f"sqlite:///file:{path.as_posix()}?mode=ro&uri=true")
    try:
        evaluation = BuyerViewingEvaluationService(
            sessionmaker(engine, expire_on_commit=False)
        ).get(listing_id)
        if evaluation is None:
            print(f"No viewing evaluation for DB {listing_id}.")
            return 0
        print(_format_evaluation(listing_id, evaluation))
        return 0
    except LookupError as error:
        print(str(error), file=sys.stderr)
        return 2
    finally:
        engine.dispose()


def _set(path: Path, args) -> int:
    engine = create_database_engine(f"sqlite:///{path.as_posix()}")
    try:
        initialize_database(engine)
        service = BuyerViewingEvaluationService(sessionmaker(engine, expire_on_commit=False))
        evaluation = service.set(
            args.listing_id,
            overall_impression=_value(OverallImpression, args.overall),
            condition_impression=_value(ConditionImpression, args.condition),
            location_impression=_value(LocationImpression, args.location),
            noise_level=_value(NoiseLevel, args.noise),
            natural_light=_value(NaturalLight, args.light),
            layout_quality=_value(LayoutQuality, args.layout),
            renovation_concern=_value(RenovationConcern, args.renovation),
        )
        print(_format_evaluation(args.listing_id, evaluation))
        return 0
    except (LookupError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 2
    finally:
        engine.dispose()


def _value(enum_type, value: str | None):
    return enum_type(value) if value is not None else None


def _format_evaluation(listing_id: int, evaluation) -> str:
    lines = [f"=== VIEWING EVALUATION: DB {listing_id} ==="]
    labels = (
        ("Overall impression", evaluation.overall_impression),
        ("Condition impression", evaluation.condition_impression),
        ("Location impression", evaluation.location_impression),
        ("Noise", evaluation.noise_level),
        ("Natural light", evaluation.natural_light),
        ("Layout", evaluation.layout_quality),
        ("Renovation concern", evaluation.renovation_concern),
    )
    lines.extend(f"{label}: {_display(value)}" for label, value in labels)
    return "\n".join(lines)


def _display(value) -> str:
    return value.value.replace("_", " ") if value is not None else "not recorded"


if __name__ == "__main__":
    raise SystemExit(main())
