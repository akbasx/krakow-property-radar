"""Prepare a local, read-only enrichment worklist from the existing queue.

Access/compliance: reads the local SQLite database and user-provided local
input files only. It never fetches URLs, makes network requests, applies facts,
creates events, or sends notifications. ``--manifest`` writes only a local,
Git-ignored helper file.
"""

import argparse
import sys
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy.orm import sessionmaker

from app.database import ListingRepository, create_database_engine
from app.enrichment_proposal import EnrichmentProposal, propose
from app.monitoring.enrichment_queue import EnrichmentEntry, _duplicate_context, build_queue

_DATABASE_PATH = Path("data/property_radar.db")
_INPUT_DIRECTORY = Path("data/enrichment_input")
_INPUT_SUFFIXES = (".txt", ".html", ".htm")


@dataclass(frozen=True, slots=True)
class ReviewEntry:
    queue_entry: EnrichmentEntry
    input_path: Path
    input_status: str
    proposal: EnrichmentProposal | None = None
    error: str | None = None


def build_review_pack(repository, *, limit: int) -> list[ReviewEntry]:
    """Reuse queue order exactly and inspect local input files without writes."""

    entries = build_queue(repository, limit=limit)
    return [_review_entry(entry) for entry in entries]


def _review_entry(entry: EnrichmentEntry) -> ReviewEntry:
    listing_id = entry.candidate.database_id
    expected = _INPUT_DIRECTORY / f"{listing_id}.txt"
    alternatives = tuple(
        _INPUT_DIRECTORY / f"{listing_id}{suffix}" for suffix in _INPUT_SUFFIXES[1:]
    )
    path = next(
        (candidate for candidate in (expected, *alternatives) if candidate.is_file()),
        expected,
    )
    if not path.is_file():
        return ReviewEntry(entry, expected, "MISSING")
    try:
        return ReviewEntry(entry, path, "READY", propose(listing_id, path))
    except (OSError, UnicodeDecodeError, ValueError) as error:
        return ReviewEntry(entry, path, "INVALID", error=str(error))


def format_review_pack(entries: list[ReviewEntry]) -> str:
    lines = ["=== ENRICHMENT REVIEW PACK ==="]
    if not entries:
        return "\n".join(lines + ["No current buyer candidates need enrichment."])
    for index, review in enumerate(entries, 1):
        entry = review.queue_entry
        candidate = entry.candidate
        assessment = candidate.buyer_assessment
        assert assessment is not None
        listing = candidate.listing
        locality = ", ".join(item for item in (listing.district, listing.city) if item)
        lines.extend((
            "",
            f"{index}. DB {candidate.database_id} | {assessment.recommendation_class.value} | "
            f"Score: {assessment.ranking_score} | {locality}",
            f"   Source: {listing.source or 'unknown'}",
            f"   URL: {entry.display_url or 'unavailable'}",
            f"   Follow-up: {entry.followup.status.value}",
            f"   Missing: {', '.join(entry.missing)}",
            f"   Input file: {review.input_path.as_posix()}",
            f"   Input status: {review.input_status}",
            *_proposal_lines(review),
            f"   Next action: {_next_action(review)}",
            f"   Duplicate: {_duplicate_context(candidate)}",
        ))
    lines.extend(("", _summary(entries)))
    return "\n".join(lines)


def _proposal_lines(review: ReviewEntry) -> tuple[str, ...]:
    if review.input_status == "MISSING":
        return ()
    if review.input_status == "INVALID":
        return (f"   Proposal: ERROR ({review.error})",)
    assert review.proposal is not None
    proposal = review.proposal
    unknown = sum(fact.value is None or fact.value == "unknown" for fact in proposal.facts.values())
    return (
        f"   Proposal: HIGH facts: {len(proposal.applicable())} | "
        f"ambiguous: {len(proposal.ambiguities)} | unknown: {unknown}",
    )


def _next_action(review: ReviewEntry) -> str:
    if review.input_status == "MISSING":
        return f"copy visible listing text to {review.input_path.as_posix()}"
    if review.input_status == "INVALID":
        return "fix local input file and rerun review pack"
    assert review.proposal is not None
    if not _unresolved_missing(review.queue_entry, review.proposal):
        return "ready for apply review"
    return "review proposal"


def _unresolved_missing(entry: EnrichmentEntry, proposal: EnrichmentProposal) -> set[str]:
    available = proposal.applicable()
    field_map = {
        "parking": {"parking"},
        "exact address": {"address"},
        "construction year": {"year"},
        "condition / renovation requirement": {"condition"},
        "floor": {"floor"},
        "elevator": {"elevator"},
        "balcony / terrace": {"balcony", "terrace"},
        "garden legal status": {"garden_legal_status"},
    }
    unresolved = set()
    for missing in entry.missing:
        fields = field_map.get(missing, set())
        if not fields or not fields & set(available):
            unresolved.add(missing)
    return unresolved


def _summary(entries: list[ReviewEntry]) -> str:
    ready = sum(entry.input_status == "READY" for entry in entries)
    missing = sum(entry.input_status == "MISSING" for entry in entries)
    proposal_ready = sum(
        entry.proposal is not None and bool(entry.proposal.applicable()) for entry in entries
    )
    ambiguous = sum(len(entry.proposal.ambiguities) for entry in entries if entry.proposal)
    return "\n".join((
        "REVIEW PACK SUMMARY",
        f"Candidates: {len(entries)}",
        f"Input ready: {ready}",
        f"Input missing: {missing}",
        f"Proposal-ready: {proposal_ready}",
        f"Ambiguous: {ambiguous}",
    ))


def _write_manifest(entries: list[ReviewEntry]) -> Path:
    path = _INPUT_DIRECTORY / "review_pack.txt"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(format_review_pack(entries) + "\n", encoding="utf-8")
    return path


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=10)
    parser.add_argument("--manifest", action="store_true")
    args = parser.parse_args(argv)
    if args.limit <= 0:
        parser.error("--limit must be positive")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    path = _DATABASE_PATH.resolve()
    if not path.is_file():
        print("No known inventory.")
        return 0
    engine = create_database_engine(f"sqlite:///file:{path.as_posix()}?mode=ro&uri=true")
    try:
        repository = ListingRepository(sessionmaker(engine, expire_on_commit=False))
        entries = build_review_pack(repository, limit=args.limit)
        output = format_review_pack(entries)
        print(output)
        if args.manifest:
            print(f"Manifest: {_write_manifest(entries).as_posix()}")
        return 0
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
