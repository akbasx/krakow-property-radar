"""Propose and explicitly apply manual facts from user-provided local files only.

Access/compliance: proposal commands read local UTF-8 text/HTML only.  They do
not fetch URLs, make network requests, send Telegram, or create listing events.
"""

import argparse
import sys
from pathlib import Path

from sqlalchemy.orm import sessionmaker

from app.database import create_database_engine, initialize_database
from app.enrichment_proposal import EnrichmentProposal, propose
from app.manual_enrichment import save_manual_facts

_DATABASE_PATH = Path("data/property_radar.db")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("propose", "apply"):
        command = commands.add_parser(name)
        command.add_argument("listing_id", type=int)
        command.add_argument("--file", type=Path, required=True)
        if name == "apply":
            command.add_argument("--fields", type=_fields)
            command.add_argument("--allow-overwrite", action="store_true")
    for name in ("batch-propose", "batch-apply"):
        command = commands.add_parser(name)
        command.add_argument("--path", type=Path, required=True)
        if name == "batch-apply":
            command.add_argument("--fields", type=_fields)
            command.add_argument("--allow-overwrite", action="store_true")
    return parser


def _fields(value: str) -> set[str]:
    fields = {item.strip() for item in value.split(",") if item.strip()}
    valid = {
        "parking", "year", "address", "condition", "floor", "elevator", "balcony",
        "terrace", "garden", "garden_legal_status", "notes",
    }
    unknown = fields - valid
    if unknown:
        raise argparse.ArgumentTypeError("Unknown field(s): " + ", ".join(sorted(unknown)))
    return fields


def main(argv=None) -> int:
    args = _parser().parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        if args.command in {"propose", "apply"}:
            proposal = propose(args.listing_id, args.file)
            print(render_proposal(proposal))
            if args.command == "propose":
                return 0
            _apply_one(proposal, args.fields, args.allow_overwrite)
            return 0
        proposals = _batch_proposals(args.path)
        for proposal in proposals:
            print(render_proposal(proposal))
        applied = 0
        if args.command == "batch-apply":
            for proposal in proposals:
                applied += _apply_one(proposal, args.fields, args.allow_overwrite, render=False)
        print(_batch_summary(proposals, applied))
        return 0
    except (LookupError, OSError, UnicodeDecodeError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 2


def _batch_proposals(path: Path) -> list[EnrichmentProposal]:
    if not path.is_dir():
        raise ValueError(f"Batch path is not a directory: {path}")
    proposals = []
    for file in sorted(path.iterdir(), key=lambda item: item.name.casefold()):
        if not file.is_file() or file.suffix.casefold() not in {".txt", ".html", ".htm"}:
            continue
        try:
            listing_id = int(file.stem)
        except ValueError as error:
            raise ValueError(f"Input filename must be a listing ID: {file.name}") from error
        proposals.append(propose(listing_id, file))
    return sorted(proposals, key=lambda item: item.listing_id)


def _apply_one(
    proposal: EnrichmentProposal,
    fields: set[str] | None,
    allow_overwrite: bool,
    *,
    render: bool = True,
) -> int:
    """Apply only accepted proposal facts through the shared manual store."""

    path = _DATABASE_PATH.resolve()
    if not path.is_file():
        raise LookupError("No known inventory.")
    values = proposal.applicable(fields)
    if not values:
        if render:
            print("NOT APPLIED: no selected HIGH-confidence, non-ambiguous facts.")
        return 0
    engine = create_database_engine(f"sqlite:///{path.as_posix()}")
    initialize_database(engine)
    try:
        with sessionmaker(engine).begin() as session:
            accepted, conflicts = save_manual_facts(
                session, proposal.listing_id, values, allow_overwrite=allow_overwrite
            )
    finally:
        engine.dispose()
    if render:
        _render_apply_result(proposal.listing_id, accepted, conflicts)
    return len(accepted)


def render_proposal(proposal: EnrichmentProposal) -> str:
    lines = [
        f"DB {proposal.listing_id}",
        f"SOURCE FILE: {proposal.source_file}",
        "",
        "PROPOSED FACTS",
    ]
    for name, fact in proposal.facts.items():
        value = "unknown" if fact.value is None else str(fact.value)
        suffix = "" if fact.confidence is None else f" [{fact.confidence.value}]"
        lines.append(f"{name.replace('_', ' ')}: {value}{suffix}")
        if fact.evidence:
            lines.append(f'  evidence: "{fact.evidence}"')
        if fact.reason:
            lines.append(f"  reason: {fact.reason}")
    lines.extend(("", "AMBIGUITIES"))
    lines.extend(f"- {name.replace('_', ' ')}" for name in proposal.ambiguities)
    if not proposal.ambiguities:
        lines.append("None")
    lines.extend(("", "NOT APPLIED", "Use apply explicitly to persist verified facts."))
    return "\n".join(lines)


def _render_apply_result(
    listing_id: int, accepted: dict[str, object], conflicts: dict[str, object]
) -> None:
    print(f"APPLY DB {listing_id}")
    print("Applied: " + (", ".join(sorted(accepted)) if accepted else "none"))
    if conflicts:
        print("Skipped existing conflicts: " + ", ".join(sorted(conflicts)))


def _batch_summary(proposals: list[EnrichmentProposal], applied: int) -> str:
    high = sum(len(item.applicable()) for item in proposals)
    ambiguous = sum(len(item.ambiguities) for item in proposals)
    unknown = sum(
        fact.value is None or fact.value == "unknown"
        for item in proposals
        for fact in item.facts.values()
    )
    return "\n".join((
        "BATCH SUMMARY",
        f"Files: {len(proposals)}",
        f"Valid listing IDs: {len(proposals)}",
        f"High-confidence proposals: {high}",
        f"Ambiguous fields: {ambiguous}",
        f"Unknown fields: {unknown}",
        f"Applied: {applied}",
    ))


if __name__ == "__main__":
    raise SystemExit(main())
