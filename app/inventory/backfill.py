"""Local-file-only manual inventory backfill orchestration.

Access/compliance: this module only reads HTML files the user saved locally. It
does not make HTTP requests, follow links, or automate portal browsing.
"""

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from app.inventory.domiporta_html import DomiportaHtmlSnapshotParser
from app.inventory.gratka_html import GratkaHtmlSnapshotParser
from app.inventory.models import InventorySeed
from app.inventory.morizon_html import MorizonHtmlSnapshotParser
from app.inventory.nieruchomosci_online_html import NieruchomosciOnlineHtmlSnapshotParser
from app.inventory.olx_html import OlxHtmlSnapshotParser
from app.inventory.otodom_html import OtodomHtmlSnapshotParser

SUPPORTED_SOURCES = ("otodom", "olx", "morizon", "gratka", "nieruchomosci_online", "domiporta")
KNOWN_SOURCES = ("otodom", "nieruchomosci_online", "morizon", "olx", "domiporta", "gratka")
HTML_SUFFIXES = {".htm", ".html"}


@dataclass(frozen=True, slots=True)
class ManualBackfillParseSummary:
    files_processed: int
    files_failed: int
    cards_found: int
    duplicates: int
    within_file_duplicates: int
    across_file_duplicates: int
    card_failures: int
    failure_reasons: dict[str, int]
    seeds: list[InventorySeed]
    unsupported_sources: tuple[str, ...]
    failure_contexts: tuple[str, ...] = ()
    encountered_identities: tuple[tuple[str, str], ...] = ()
    promoted_cards: int = 0


def parse_manual_backfill(
    source: str,
    path: Path,
    *,
    observed_at: datetime | None = None,
) -> ManualBackfillParseSummary:
    """Parse explicit local HTML files for one supported source.

    A malformed/unreadable file is counted and skipped, allowing the rest of a
    manually supplied directory to be imported safely.
    """

    source = source.casefold()
    if source not in KNOWN_SOURCES:
        raise ValueError(f"Unknown local inventory source: {source}")
    if source not in SUPPORTED_SOURCES:
        return ManualBackfillParseSummary(0, 0, 0, 0, 0, 0, 0, {}, [], (source,))
    paths = _html_paths(path)
    parser = {
        "otodom": OtodomHtmlSnapshotParser(),
        "olx": OlxHtmlSnapshotParser(),
        "morizon": MorizonHtmlSnapshotParser(),
        "gratka": GratkaHtmlSnapshotParser(),
        "nieruchomosci_online": NieruchomosciOnlineHtmlSnapshotParser(),
        "domiporta": DomiportaHtmlSnapshotParser(),
    }[source]
    timestamp = observed_at or datetime.now(UTC)
    cards_found = duplicates = within_file_duplicates = across_file_duplicates = 0
    card_failures = files_failed = 0
    failure_reasons: Counter[str] = Counter()
    unique: dict[tuple[str, str], InventorySeed] = {}
    failure_contexts: list[str] = []
    encountered: list[tuple[str, str]] = []
    promoted_cards = 0
    for input_path in paths:
        try:
            result = parser.parse_file(input_path, observed_at=timestamp)
        except Exception as error:  # One manually saved broken page must not stop the batch.
            files_failed += 1
            failure_contexts.append(
                f"{input_path.name}: read/parse failure ({type(error).__name__})"
            )
            continue
        cards_found += result.cards_found
        promoted_cards += getattr(result, "promoted_cards", 0)
        duplicates += result.duplicates
        within_file_duplicates += result.duplicates
        card_failures += result.failures
        encountered.extend((source, identity)
                           for identity in getattr(result, "encountered_identities", ()))
        failure_contexts.extend(
            f"{input_path.name}: {context}"
            for context in getattr(result, "failure_contexts", ())
        )
        reasons = getattr(result, "failure_reasons", {})
        if reasons:
            failure_reasons.update(reasons)
        elif result.failures:
            failure_reasons["other"] += result.failures
        for seed in result.seeds:
            identity = (seed.listing.source, seed.listing.source_listing_id)
            if identity in unique:
                if unique[identity].listing.property_type != seed.listing.property_type:
                    card_failures += 1
                    failure_reasons["identity_type_conflict"] += 1
                    failure_contexts.append(
                        f"{input_path.name}: {identity[1]}: identity_type_conflict"
                    )
                    continue
                duplicates += 1
                across_file_duplicates += 1
                continue
            unique[identity] = seed
    return ManualBackfillParseSummary(
        len(paths),
        files_failed,
        cards_found,
        duplicates,
        within_file_duplicates,
        across_file_duplicates,
        card_failures,
        dict(failure_reasons),
        list(unique.values()),
        (),
        tuple(failure_contexts[:20]),
        tuple(encountered),
        promoted_cards,
    )


def parse_all_manual_backfill(
    root: Path,
    *,
    observed_at: datetime | None = None,
) -> ManualBackfillParseSummary:
    """Read each known source directory, never discovering files elsewhere."""

    summaries = [
        parse_manual_backfill(source, root / source, observed_at=observed_at)
        for source in KNOWN_SOURCES
        if (root / source).is_dir()
    ]
    return _combine(summaries)


def _html_paths(path: Path) -> list[Path]:
    if path.is_file():
        return [path] if path.suffix.casefold() in HTML_SUFFIXES else []
    if not path.is_dir():
        return []
    return sorted(
        item
        for item in path.iterdir()
        if item.is_file() and item.suffix.casefold() in HTML_SUFFIXES
    )


def _combine(summaries: Iterable[ManualBackfillParseSummary]) -> ManualBackfillParseSummary:
    files_processed = files_failed = cards_found = duplicates = card_failures = 0
    within_file_duplicates = across_file_duplicates = 0
    failure_reasons: Counter[str] = Counter()
    unsupported: list[str] = []
    failure_contexts: list[str] = []
    encountered: list[tuple[str, str]] = []
    promoted_cards = 0
    unique: dict[tuple[str, str], InventorySeed] = {}
    for summary in summaries:
        files_processed += summary.files_processed
        files_failed += summary.files_failed
        cards_found += summary.cards_found
        duplicates += summary.duplicates
        within_file_duplicates += summary.within_file_duplicates
        across_file_duplicates += summary.across_file_duplicates
        card_failures += summary.card_failures
        failure_reasons.update(summary.failure_reasons)
        unsupported.extend(summary.unsupported_sources)
        failure_contexts.extend(summary.failure_contexts)
        encountered.extend(summary.encountered_identities)
        promoted_cards += summary.promoted_cards
        for seed in summary.seeds:
            identity = (seed.listing.source, seed.listing.source_listing_id)
            if identity in unique:
                duplicates += 1
                across_file_duplicates += 1
            else:
                unique[identity] = seed
    return ManualBackfillParseSummary(
        files_processed,
        files_failed,
        cards_found,
        duplicates,
        within_file_duplicates,
        across_file_duplicates,
        card_failures,
        dict(failure_reasons),
        list(unique.values()),
        tuple(unsupported),
        tuple(failure_contexts[:20]),
        tuple(encountered),
        promoted_cards,
    )


def main(argv=None) -> int:
    """Expose the explicit ``python -m app.inventory.backfill`` command."""

    from app.inventory.backfill_cli import main as cli_main

    return cli_main(argv)


if __name__ == "__main__":
    raise SystemExit(main())
