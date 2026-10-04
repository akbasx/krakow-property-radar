"""Detailed local-parser audit with optional strictly read-only DB identity comparison."""

import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path

from app.gmail.parsers.nieruchomosci_online_urls import (
    canonical_nieruchomosci_url,
    nieruchomosci_identity,
)
from app.inventory.domiporta_html import canonical_domiporta_url, domiporta_identity
from app.inventory.gratka_html import canonical_gratka_url, gratka_identity
from app.inventory.morizon_html import canonical_morizon_url, morizon_identity

DATABASE_PATH = Path("data/property_radar.db")


def print_parser_audit(parsed, *, compare_existing: bool = True) -> bool:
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
    if any(item.source == "gratka" for item in listings) or (
        "unsupported_gratka_offer_identity" in parsed.failure_reasons
    ):
        unsupported = parsed.failure_reasons.get("unsupported_gratka_offer_identity", 0)
        print(f"UNSUPPORTED GRATKA /oi/ CARDS: {unsupported}")
        print(f"OTHER INVALID CARDS: {parsed.card_failures - unsupported}")
    for field in ("canonical_url", "price", "area", "rooms", "location"):
        print(f"MISSING {field.upper()}: {parsed.failure_reasons.get('missing_' + field, 0)}")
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
    if any(item.source == "gratka" for item in listings):
        gratka_ids = sum(item.source == "gratka" and item.source_listing_id.isdigit()
                         for item in listings)
        print(f"EXPLICIT GRATKA IDS (unique): {gratka_ids}")
        print(f"PROMOTED GRATKA CARDS: {parsed.promoted_cards}")
    if any(item.source == "nieruchomosci_online" for item in listings):
        print("EXPLICIT NIERUCHOMOSCI ONLINE IDS (unique): " + str(sum(
            item.source == "nieruchomosci_online" and item.source_listing_id.isdigit()
            for item in listings
        )))
        print(f"PROMOTED NIERUCHOMOSCI ONLINE CARDS: {parsed.promoted_cards}")
        print(f"ARCHIVED CARDS SKIPPED: {parsed.failure_reasons.get('archived_listing', 0)}")
    if any(item.source == "domiporta" for item in listings):
        print("EXPLICIT DOMIPORTA IDS (unique): " + str(sum(
            item.source == "domiporta" for item in listings
        )))
        print("  DPRP UNIT IDS (unique): " + str(sum(
            item.source == "domiporta" and item.source_listing_id.startswith("dprp-")
            for item in listings
        )))
        print(f"PROMOTED DOMIPORTA CARDS: {parsed.promoted_cards}")
    print(f"AMBIGUOUS/SKIPPED COUNT: {parsed.card_failures + parsed.files_failed}")
    for context in parsed.failure_contexts:
        print(f"SKIPPED: {context}")
    matches, mismatches = _compare_existing(listings) if compare_existing else (None, [])
    if not compare_existing:
        print("DB COMPARISON: explicitly skipped; no database opened")
    if matches is None:
        print("EXISTING DB IDENTITIES: unavailable (no readable local inventory DB)")
        print("NEW IDENTITIES: unknown until DB identity comparison succeeds")
    else:
        print(f"EXISTING DB IDENTITIES: {matches}")
        print(f"NEW IDENTITIES: {len(listings) - matches}")
    db_type_conflicts = sum("TYPE CONFLICT" in message for message in mismatches)
    snapshot_type_conflicts = (parsed.failure_reasons.get("identity_type_conflict", 0)
                               + parsed.failure_reasons.get("property_type_conflict", 0))
    print(f"IDENTITY MISMATCHES: {len(mismatches) - db_type_conflicts}")
    print(f"CROSS-TYPE CONFLICTS: {db_type_conflicts + snapshot_type_conflicts}")
    for mismatch in mismatches[:20]:
        print(mismatch)
    for item in listings[:5]:
        print(f"SAMPLE {item.source}:{item.source_listing_id} | {item.price_pln:,} PLN | "
              f"{item.area_m2:g} m² | {item.rooms} rooms | {item.description.splitlines()[0]} | "
              f"{item.title} | {item.url}")
    print("No import performed. No DB writes, events, outbox records, or Telegram sends.")
    return bool(mismatches or snapshot_type_conflicts)


def _compare_existing(listings) -> tuple[int | None, list[str]]:
    if not DATABASE_PATH.is_file():
        return None, []
    try:
        uri = f"file:{DATABASE_PATH.resolve().as_posix()}?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as connection:
            columns = {row[1] for row in connection.execute("PRAGMA table_info(listings)")}
            type_column = "property_type" if "property_type" in columns else "NULL"
            rows = connection.execute(
                f"SELECT id, source, source_listing_id, url, {type_column} FROM listings"
            ).fetchall()
            has_aliases = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='listing_identity_aliases'"
            ).fetchone()
            aliases = connection.execute(
                "SELECT source, alias_listing_id, listing_id FROM listing_identity_aliases"
            ).fetchall() if has_aliases else []
    except sqlite3.Error:
        return None, []
    existing = {(source, identity) for _, source, identity, _, _ in rows}
    alias_targets = {(source, identity): listing_id for source, identity, listing_id in aliases}
    existing.update(alias_targets)
    matches = sum((item.source, item.source_listing_id) in existing for item in listings)
    helpers = {"morizon": (canonical_morizon_url, morizon_identity),
               "gratka": (canonical_gratka_url, gratka_identity),
               "nieruchomosci_online": (canonical_nieruchomosci_url, nieruchomosci_identity),
               "domiporta": (canonical_domiporta_url, domiporta_identity)}
    parsed_ids = {(item.source, item.source_listing_id) for item in listings}
    urls = {(item.source, item.url): item.source_listing_id for item in listings}
    if any(item.source == "gratka" for item in listings):
        print(f"EXISTING PRODUCTION GRATKA RECORDS: {sum(row[1] == 'gratka' for row in rows)}")
    audit_nieruchomosci = any(item.source == "nieruchomosci_online" for item in listings)
    if audit_nieruchomosci:
        print("EXISTING PRODUCTION NIERUCHOMOSCI ONLINE RECORDS: " + str(sum(
            row[1] == "nieruchomosci_online" for row in rows
        )))
    parsed_types = {(item.source, item.source_listing_id): item.property_type.value
                    for item in listings}
    mismatches = []
    for db_id, source, identity, raw_url, property_type in rows:
        if source not in helpers:
            continue
        canonicalize, identity_from_url = helpers[source]
        url = canonicalize(raw_url)
        token = identity_from_url(url) if url else None
        evidenced_id = urls.get((source, url)) or (
            token if (source, token) in parsed_ids else None
        )
        if audit_nieruchomosci and source == "nieruchomosci_online":
            evidenced_id = evidenced_id or token
        local_type = parsed_types.get((source, identity))
        if local_type is None:
            local_type = next((parsed_types[key] for key, target in alias_targets.items()
                               if target == db_id and key in parsed_types), None)
        local_type = local_type or parsed_types.get((source, evidenced_id))
        if property_type and local_type and property_type != local_type:
            mismatches.append(
                f"STOP: TYPE CONFLICT DB{db_id} {identity}: "
                f"stored={property_type}; snapshot={local_type}"
            )
        if (evidenced_id and identity != evidenced_id
                and alias_targets.get((source, evidenced_id)) != db_id):
            mismatches.append(
                f"STOP: DB{db_id} stored={identity}; local URL identity={evidenced_id}"
            )
    return matches, mismatches
