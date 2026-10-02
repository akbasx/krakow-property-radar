"""Detailed local-parser audit with optional strictly read-only DB identity comparison."""

import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path

from app.inventory.morizon_html import canonical_morizon_url, morizon_identity

DATABASE_PATH = Path("data/property_radar.db")


def print_parser_audit(parsed) -> bool:
    """Print parser facts, not eligibility promises. Return whether identity mismatches exist."""

    listings = [seed.listing for seed in parsed.seeds]
    types = Counter(item.property_type.value for item in listings)
    prices = [item.price_pln for item in listings]
    areas = [item.area_m2 for item in listings]
    print("=== READ-ONLY PARSER AUDIT ===")
    print(f"FILES: {parsed.files_processed}; READ/PARSE FAILURES: {parsed.files_failed}")
    print(f"RAW CARDS: {parsed.cards_found}")
    print(f"VALID CARDS: {parsed.cards_found - parsed.card_failures}")
    print(f"INVALID CARDS: {parsed.card_failures}")
    print(f"UNIQUE IDENTITIES: {len(listings)}")
    print(f"DUPLICATES (valid cards): {parsed.duplicates}")
    if parsed.encountered_identities:
        raw_ids = parsed.encountered_identities
        print(f"RAW USABLE URL IDENTITIES: {len(raw_ids)}; UNIQUE: {len(set(raw_ids))}; "
              f"REPEATED: {len(raw_ids) - len(set(raw_ids))}")
    print(f"APARTMENTS: {types['apartment']}; HOUSES: {types['house']}")
    print(f"MIN/MAX PRICE: {min(prices) if prices else 'N/A'}/{max(prices) if prices else 'N/A'}")
    print(f"MIN/MAX AREA: {min(areas) if areas else 'N/A'}/{max(areas) if areas else 'N/A'}")
    fallback = sum(item.source_listing_id.startswith("url-") for item in listings)
    print(f"IDENTITY FALLBACK COUNT (unique): {fallback}")
    print(f"EXPLICIT MZN IDENTITIES (unique): "
          f"{sum(item.source_listing_id.startswith('mzn') for item in listings)}")
    print(f"AMBIGUOUS/SKIPPED COUNT: {parsed.card_failures + parsed.files_failed}")
    for context in parsed.failure_contexts:
        print(f"SKIPPED: {context}")
    matches, mismatches = _compare_existing(listings)
    if matches is None:
        print("EXISTING DB IDENTITIES: unavailable (no readable local inventory DB)")
        print("NEW IDENTITIES: unknown until DB identity comparison succeeds")
    else:
        print(f"EXISTING DB IDENTITIES: {matches}")
        print(f"NEW IDENTITIES: {len(listings) - matches}")
    print(f"IDENTITY MISMATCHES: {len(mismatches)}")
    for mismatch in mismatches[:20]:
        print(mismatch)
    for item in listings[:5]:
        print(f"SAMPLE {item.source}:{item.source_listing_id} | {item.price_pln:,} PLN | "
              f"{item.area_m2:g} m² | {item.rooms} rooms | {item.description.splitlines()[0]} | "
              f"{item.title} | {item.url}")
    print("House snapshots still required for Morizon.")
    print("No import performed. No DB writes, events, outbox records, or Telegram sends.")
    return bool(mismatches)


def _compare_existing(listings) -> tuple[int | None, list[str]]:
    if not DATABASE_PATH.is_file():
        return None, []
    try:
        uri = f"file:{DATABASE_PATH.resolve().as_posix()}?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as connection:
            rows = connection.execute(
                "SELECT id, source, source_listing_id, url FROM listings"
            ).fetchall()
            has_aliases = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='listing_identity_aliases'"
            ).fetchone()
            aliases = connection.execute(
                "SELECT source, alias_listing_id, listing_id FROM listing_identity_aliases"
            ).fetchall() if has_aliases else []
    except sqlite3.Error:
        return None, []
    existing = {(source, identity) for _, source, identity, _ in rows}
    alias_targets = {(source, identity): listing_id for source, identity, listing_id in aliases}
    existing.update(alias_targets)
    matches = sum((item.source, item.source_listing_id) in existing for item in listings)
    parsed_ids = {item.source_listing_id for item in listings if item.source == "morizon"}
    urls = {item.url: item.source_listing_id for item in listings if item.source == "morizon"}
    mismatches = []
    for db_id, source, identity, raw_url in rows:
        if source != "morizon":
            continue
        url = canonical_morizon_url(raw_url)
        token = morizon_identity(url) if url else None
        evidenced_id = urls.get(url) or (token if token in parsed_ids else None)
        if (evidenced_id and identity != evidenced_id
                and alias_targets.get((source, evidenced_id)) != db_id):
            mismatches.append(
                f"STOP: DB{db_id} stored={identity}; local URL identity={evidenced_id}"
            )
    return matches, mismatches
