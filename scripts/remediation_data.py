"""Offline evidence, guarded corrections and exhaustive SQLite diffs. No bootstrap/network."""

import hashlib
import json
import re
import sqlite3
import time
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path

from app.inventory.olx_html import OlxHtmlSnapshotParser
from app.normalize import classify_property_condition

FACT_RULES = {
    (1122, "price_pln"): ("olx", 7150, 884000),
    (1205, "condition"): ("otodom", "new", "developer_standard"),
    (1294, "condition"): ("otodom", "new", "developer_standard"),
}
DERIVED_FIELDS = {
    "opportunity_score",
    "opportunity_tier",
    "is_shortlisted",
    "scoring_reasons",
    "scoring_cautions",
    "opportunity_scored_at",
}
REQUIRED_TABLES = {
    "listings",
    "listing_identity_aliases",
    "price_history",
    "notification_outbox",
    "recommendations",
    "manual_listing_enrichments",
    "buyer_decisions",
    "shared_buyer_migration",
    "property_clusters",
    "property_cluster_members",
}


class Stop(RuntimeError):
    """Fixed, non-secret operator diagnostic."""


def canonical(value):
    return json.dumps(
        value, sort_keys=True, ensure_ascii=True, separators=(",", ":"), allow_nan=False
    ).encode("ascii")


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def file_hash(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


@contextmanager
def readonly(path):
    connection = sqlite3.connect(Path(path).as_uri() + "?mode=ro", uri=True, timeout=15)
    connection.row_factory = sqlite3.Row
    try:
        connection.execute("PRAGMA query_only=ON")
        connection.execute("BEGIN")
        yield connection
    finally:
        connection.rollback()
        connection.close()


def quote(name):
    return '"' + name.replace('"', '""') + '"'


def rows(connection, table):
    return [dict(row) for row in connection.execute("SELECT * FROM " + quote(table))]


def snapshot(connection):
    """Hashes retain table/row evidence without saving messages, notes or buyer IDs."""
    schema = [
        list(row)
        for row in connection.execute(
            "SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY type,name"
        )
    ]
    tables = [
        r[0]
        for r in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
        )
    ]
    if not REQUIRED_TABLES <= set(tables):
        raise Stop("Required production schema absent; no bootstrap is permitted")
    integrity = [r[0] for r in connection.execute("PRAGMA integrity_check")]
    fk = len(connection.execute("PRAGMA foreign_key_check").fetchall())
    if integrity != ["ok"] or fk:
        raise Stop("Database integrity or foreign-key validation failed")
    result = {
        "integrity": integrity,
        "fk": fk,
        "schema_hash": digest(schema),
        "counts": {},
        "table_hashes": {},
        "listing_hashes": {},
    }
    for table in tables:
        values = rows(connection, table)
        result["counts"][table] = len(values)
        result["table_hashes"][table] = digest(sorted(digest(row) for row in values))
        if table == "listings":
            result["listing_hashes"] = {str(row["id"]): digest(row) for row in values}
            result["identity_hash"] = digest(
                sorted(
                    (row["id"], row["source"], row["source_listing_id"], row["url"])
                    for row in values
                )
            )
    result["source_counts"] = dict(
        connection.execute("SELECT source,count(*) FROM listings GROUP BY source")
    )
    result["events"] = dict(
        connection.execute(
            "SELECT event_type,count(*) FROM notification_outbox GROUP BY event_type"
        )
    )
    result["outbox_status"] = dict(
        connection.execute("SELECT status,count(*) FROM notification_outbox GROUP BY status")
    )
    result["delivered"] = connection.execute(
        "SELECT count(*) FROM notification_outbox WHERE delivered_at IS NOT NULL"
    ).fetchone()[0]
    return result


def capture(path):
    with readonly(path) as connection:
        return snapshot(connection)


def shared_inactive(connection):
    if (
        connection.execute("SELECT count(*) FROM shared_buyer_migration").fetchone()[0]
        or (connection.execute("SELECT count(*) FROM buyer_decisions").fetchone()[0])
    ):
        raise Stop("Shared Buyer state is active or unexpected")


def context_hash(row):
    return digest(
        {
            key: row[key]
            for key in (
                "source",
                "source_listing_id",
                "url",
                "title",
                "description",
                "transaction_type",
            )
        }
    )


def overrides(connection):
    direct = {row["listing_id"]: row for row in rows(connection, "manual_listing_enrichments")}
    members = rows(connection, "property_cluster_members")
    cluster_manual = {}
    for member in members:
        if member["listing_id"] in direct:
            cluster_manual.setdefault(member["cluster_id"], []).append(direct[member["listing_id"]])
    result = dict(direct)
    for member in members:
        if member["cluster_id"] in cluster_manual:
            # Conservative: any manual record within the existing cluster blocks
            # corrections. Never guess its representative or override precedence.
            result[member["listing_id"]] = cluster_manual[member["cluster_id"]]
    return result


def price_evidence(row, paths):
    matches = []
    for path in paths:
        path = Path(path)
        # Local files only; never fetch URLs or follow redirects.
        for seed in OlxHtmlSnapshotParser().parse_file(path).seeds:
            listing = seed.listing
            if (listing.source, listing.source_listing_id) == (
                row["source"],
                row["source_listing_id"],
            ):
                if str(listing.url) != row["url"] or listing.title != row["title"]:
                    return None, "DEFER_AMBIGUOUS"
                matches.append(
                    (
                        listing.price_pln,
                        {
                            "type": "USER_SAVED_LOCAL_OLX_CARD",
                            "path": str(path),
                            "sha256": file_hash(path),
                            "summary": "Local parser matches exact source identity, URL and title",
                        },
                    )
                )
    if not matches:
        return None, "DEFER_NO_EVIDENCE"
    if {value for value, _ in matches} != {884000}:
        return None, "DEFER_AMBIGUOUS"
    return matches[0][1], "APPLY"


def proposals(connection, evidence_paths=()):
    candidates = connection.execute(
        "SELECT * FROM listings WHERE id IN (1122,1205,1294) "
        "OR city COLLATE BINARY='Krakow' ORDER BY id"
    ).fetchall()
    manual = overrides(connection)
    entries = []
    found = set()
    for record in candidates:
        row = dict(record)
        rules = [(key[1], rule) for key, rule in FACT_RULES.items() if key[0] == row["id"]]
        if row["city"] == "Krakow":
            rules.append(("city", (row["source"], "Krakow", "Krak\u00f3w")))
        for field, (source, old, new) in rules:
            found.add((row["id"], field))
            override = manual.get(row["id"])
            entry = {
                "listing_id": row["id"],
                "source": row["source"],
                "source_listing_id": row["source_listing_id"],
                "context_hash": context_hash(row),
                "field": field,
                "expected_old": old,
                "new": new,
                "observed": row[field],
                "override_hash": digest(override),
                "manual_override": "PRESENT" if override else "ABSENT",
                "confidence": "NONE",
                "evidence": None,
            }
            disposition = "SKIP_CHANGED"
            if row["source"] == source and row["transaction_type"] == "sale":
                if row[field] == new:
                    disposition = "ALREADY_CORRECT"
                elif row[field] == old:
                    if override:
                        disposition = "MANUAL_OVERRIDE_BLOCKED"
                    elif field == "price_pln":
                        entry["evidence"], disposition = price_evidence(row, evidence_paths)
                    elif field == "condition":
                        text = " ".join(
                            value for value in (row["title"], row["description"]) if value
                        )
                        if (
                            re.search(r"\b(?:dewelopersk|developersk)(?:i|im)\b", text, re.I)
                            and classify_property_condition(text).value == new
                        ):
                            entry["evidence"] = {
                                "type": "PERSISTED_ROW_EXPLICIT_DEVELOPER_FINISH",
                                "sha256": digest(text),
                                "summary": "Explicit developer finish; current classifier agrees",
                            }
                            disposition = "APPLY"
                        else:
                            disposition = "DEFER_NO_EVIDENCE"
                    else:
                        entry["evidence"] = {
                            "type": "EXACT_CANONICAL_CITY_ALIAS",
                            "sha256": digest(row["city"]),
                            "summary": "Binary-exact Krakow canonical alias; no fuzzy geography",
                        }
                        disposition = "APPLY"
            entry["disposition"] = disposition
            entry["confidence"] = "HIGH" if entry["evidence"] else "NONE"
            entries.append(entry)
    for (listing_id, field), (source, old, new) in FACT_RULES.items():
        if (listing_id, field) not in found:
            entries.append(
                {
                    "listing_id": listing_id,
                    "source": source,
                    "field": field,
                    "expected_old": old,
                    "new": new,
                    "disposition": "SKIP_CHANGED",
                    "evidence": None,
                    "confidence": "NONE",
                    "reason": "Listing absent",
                }
            )
    return entries


def validate_rule(entry):
    key = (entry["listing_id"], entry["field"])
    rule = FACT_RULES.get(key)
    if (
        entry["field"] == "city"
        and entry["expected_old"] == "Krakow"
        and (entry["new"] == "Krak\u00f3w" and type(entry["listing_id"]) is int)
    ):
        return
    if rule != (entry["source"], entry["expected_old"], entry["new"]):
        raise Stop("Unauthorized correction field or value")


def revalidate(connection, proposed, evidence_paths):
    fresh = {(e["listing_id"], e["field"]): e for e in proposals(connection, evidence_paths)}
    final = []
    reviewed = {(e["listing_id"], e["field"]) for e in proposed}
    for entry in proposed:
        if entry["disposition"] != "APPLY":
            final.append(entry)
            continue
        validate_rule(entry)
        current = fresh.get((entry["listing_id"], entry["field"]))
        checked = dict(entry)
        if current:
            checked["observed"] = current.get("observed")
        if current and any(
            current.get(key) != entry.get(key)
            for key in ("source", "source_listing_id", "context_hash")
        ):
            checked["disposition"] = "SKIP_CHANGED"
        elif current and current["disposition"] == "ALREADY_CORRECT":
            checked["disposition"] = "ALREADY_CORRECT"
        elif not current or any(
            current.get(key) != entry.get(key)
            for key in ("source", "source_listing_id", "context_hash", "override_hash", "evidence")
        ):
            checked["disposition"] = "SKIP_CHANGED"
        elif current["disposition"] != "APPLY":
            checked["disposition"] = current["disposition"]
        final.append(checked)
    for key, entry in fresh.items():
        if key not in reviewed:
            entry = dict(entry)
            entry["disposition"] = "DEFER_AMBIGUOUS"
            entry["reason"] = "New candidate since review; generate a new plan to authorize it"
            final.append(entry)
    return final


def authorized_diff(before_rows, after_rows, entries, derived):
    """Field-by-field proof, independent of table hashes and SQLite triggers."""
    if before_rows.keys() != after_rows.keys():
        raise Stop("Listing insertion/deletion detected")
    allowed = {
        (e["listing_id"], e["field"]): e["new"] for e in entries if e["disposition"] == "APPLY"
    }
    for item in derived:
        for field, value in item["new"].items():
            if field not in DERIVED_FIELDS:
                raise Stop("Unauthorized derived field")
            allowed[item["listing_id"], field] = value
    diff = []
    for listing_id, old in before_rows.items():
        new = after_rows[listing_id]
        for field in old:
            if old[field] != new[field]:
                if (listing_id, field) not in allowed or allowed[listing_id, field] != new[field]:
                    raise Stop("Unauthorized listing-field mutation")
                diff.append(
                    {"listing_id": listing_id, "field": field, "old": old[field], "new": new[field]}
                )
    return diff


def correction_engine(
    path,
    entries,
    derived,
    baseline,
    expected=None,
    fault=lambda _: None,
    *,
    validator=validate_rule,
    revalidator=None,
    required_change_count=None,
):
    """One guarded transaction, including exhaustive audit before COMMIT."""
    connection = sqlite3.connect(Path(path).as_uri() + "?mode=rw", uri=True, timeout=0)
    connection.row_factory = sqlite3.Row
    try:
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("BEGIN IMMEDIATE")
        before = snapshot(connection)
        if before != baseline:
            raise Stop("Database changed before correction transaction")
        if revalidator is not None:
            revalidator(connection)
        old_rows = {r["id"]: r for r in rows(connection, "listings")}
        manual = overrides(connection)
        affected = {e["listing_id"] for e in entries if e["disposition"] == "APPLY"}
        if any(item["listing_id"] not in affected for item in derived):
            raise Stop("Derived update refers to an uncorrected listing")
        for entry in entries:
            if entry["disposition"] != "APPLY":
                continue
            validator(entry)
            row = old_rows.get(entry["listing_id"])
            if (
                not row
                or context_hash(row) != entry["context_hash"]
                or (digest(manual.get(entry["listing_id"])) != entry["override_hash"])
            ):
                raise Stop("Listing identity/evidence/manual guard failed")
            cursor = connection.execute(
                f"UPDATE listings SET {quote(entry['field'])}=? "
                f"WHERE id=? AND source=? AND source_listing_id=? "
                f"AND {quote(entry['field'])} IS ?",
                (
                    entry["new"],
                    entry["listing_id"],
                    entry["source"],
                    entry["source_listing_id"],
                    entry["expected_old"],
                ),
            )
            if cursor.rowcount != 1:
                raise Stop("Expected-old-value guard failed; entire transaction rolled back")
        for item in derived:
            fields = sorted(item["new"])
            if not set(fields) <= DERIVED_FIELDS:
                raise Stop("Unauthorized derived fields")
            setters = ",".join(quote(field) + "=?" for field in fields)
            guards = " AND ".join(quote(field) + " IS ?" for field in fields)
            cursor = connection.execute(
                f"UPDATE listings SET {setters} WHERE id=? AND {guards}",
                [item["new"][f] for f in fields]
                + [item["listing_id"]]
                + [item["old"][f] for f in fields],
            )
            if cursor.rowcount != 1:
                raise Stop("Derived-state old-value guard failed")
        fault("inside_transaction")
        after = snapshot(connection)
        new_rows = {r["id"]: r for r in rows(connection, "listings")}
        diff = authorized_diff(old_rows, new_rows, entries, derived)
        if required_change_count is not None:
            direct = {(e["listing_id"], e["field"]) for e in entries}
            if sum((d["listing_id"], d["field"]) in direct for d in diff) != required_change_count:
                raise Stop("Enrichment change count mismatch; entire transaction rolled back")
        unchanged = (
            before["counts"] == after["counts"]
            and before["source_counts"] == after["source_counts"]
            and before["identity_hash"] == after["identity_hash"]
            and before["schema_hash"] == after["schema_hash"]
        )
        other_tables = [
            t
            for t in before["table_hashes"]
            if t != "listings" and before["table_hashes"][t] != after["table_hashes"][t]
        ]
        if not unchanged or other_tables or (expected is not None and after != expected):
            raise Stop("Unexpected database side effects; entire transaction rolled back")
        for entry in entries:
            if entry["disposition"] == "APPLY" and (
                new_rows[entry["listing_id"]][entry["field"]] != entry["new"]
            ):
                raise Stop("Correction result mismatch")
        connection.commit()
        fault("after_commit")
        return {"snapshot": after, "listing_diff": diff, "other_table_changes": other_tables}
    finally:
        connection.rollback()
        connection.close()


def backup(source, target, *, monotonic=time.monotonic):
    if target.exists():
        raise Stop("Backup destination already exists")
    deadline = monotonic() + 60

    def progress(status, remaining, total):
        if monotonic() > deadline:
            raise Stop("SQLite backup deadline exceeded; retain partial copy for review")

    with readonly(source) as src, closing(sqlite3.connect(target)) as dst:
        src.backup(dst, pages=128, progress=progress, sleep=0.1)
        # Only the audit copy: remove sidecar dependence before hashing the closed file.
        mode = dst.execute("PRAGMA journal_mode=DELETE").fetchone()[0]
        if mode != "delete":
            raise Stop("Backup journal finalization failed")
    verified = capture(target)
    return {"path": str(target), "sha256": file_hash(target), "snapshot": verified}


def derived_state(connection, entries, profile_path, scored_at, *, score_fields=None):
    """Pure existing scorers, only affected IDs; no repository/ingestion/delivery call."""
    from app.config_loader import load_search_profile
    from app.database.conversion import record_to_listing
    from app.database.models import ListingRecord
    from app.filters import FilterDecision, HardFilterEngine
    from app.manual_enrichment import apply_manual_facts
    from app.scoring import BuyerAssessmentService, OpportunityScorer

    profile = load_search_profile(profile_path)
    hard_filter = HardFilterEngine(profile)
    scorer = OpportunityScorer(profile)
    buyer = BuyerAssessmentService(profile)
    changes = {}
    score_ids = set()
    score_fields = {"price_pln", "condition"} if score_fields is None else score_fields
    for entry in entries:
        if entry["disposition"] == "APPLY":
            changes.setdefault(entry["listing_id"], {})[entry["field"]] = entry["new"]
            if entry["field"] in score_fields:
                score_ids.add(entry["listing_id"])
    manual = overrides(connection)
    updates, diagnostics = [], []
    for row in rows(connection, "listings"):
        if row["id"] not in score_ids:
            continue
        revised = row | changes[row["id"]]
        for field in (
            "fetched_at",
            "published_at",
            "first_seen_at",
            "last_seen_at",
            "opportunity_scored_at",
        ):
            if isinstance(revised.get(field), str):
                revised[field] = datetime.fromisoformat(revised[field])
        listing = record_to_listing(ListingRecord(**revised))
        facts = manual.get(row["id"])
        if facts:
            raise Stop("Manual facts on affected record/cluster require review")
        listing = apply_manual_facts(listing, None)
        result = hard_filter.evaluate(listing)
        score = None if result.decision is FilterDecision.REJECT else scorer.score(listing, result)
        new = dict(
            opportunity_score=score.score if score else None,
            opportunity_tier=score.tier.value if score else None,
            is_shortlisted=int(score.shortlisted) if score else 0,
            scoring_reasons=json.dumps(score.reasons, ensure_ascii=False) if score else None,
            scoring_cautions=json.dumps(score.cautions, ensure_ascii=False) if score else None,
            opportunity_scored_at=scored_at,
        )
        updates.append({"listing_id": row["id"], "old": {f: row[f] for f in new}, "new": new})
        assessment = buyer.assess(listing, result, score, None) if score else None
        diagnostics.append(
            {
                "listing_id": row["id"],
                "persisted_old_score": row["opportunity_score"],
                "new_opportunity_score": new["opportunity_score"],
                "ranking_score_without_market_context": assessment.ranking_score
                if assessment
                else None,
                "inventory_rank": "Not recomputed; report-time ranking remains dynamic",
            }
        )
    return updates, diagnostics
