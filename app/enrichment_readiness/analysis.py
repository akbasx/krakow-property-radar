"""Explicit SQLite read-only readiness analysis; never initialize a repository."""

import json
import sqlite3
from collections import Counter, defaultdict
from contextlib import contextmanager
from pathlib import Path

from app.enrichment_readiness.local_files import load_manifest
from app.enrichment_readiness.rules import extract

FIELDS = {"parking": "has_parking", "year": "construction_year", "condition": "condition"}
MANUAL_FIELDS = {"parking": "parking_status", "year": "construction_year", "condition": "condition"}
DISPOSITIONS = (
    "PROPOSE",
    "ALREADY_KNOWN",
    "CONFLICT",
    "AMBIGUOUS",
    "NO_EVIDENCE",
    "MANUAL_OVERRIDE_BLOCKED",
)


@contextmanager
def read_only_database(path):
    """Existing file only, encoded URI, query_only and an allow-list authorizer.

    BEGIN pins a consistent read transaction across batched evidence loads.
    No immutable flag: SQLite must honor WAL state on an authorized snapshot.
    """
    path = Path(path).resolve(strict=True)
    if not path.is_file():
        raise ValueError("Database must be an existing file")
    connection = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    try:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only=ON")
        allowed = {
            sqlite3.SQLITE_SELECT,
            sqlite3.SQLITE_READ,
            sqlite3.SQLITE_FUNCTION,
            sqlite3.SQLITE_TRANSACTION,
            sqlite3.SQLITE_RECURSIVE,
        }

        def authorize(action, arg1, arg2, database, trigger):
            if action in allowed or (
                action == sqlite3.SQLITE_PRAGMA and arg1 == "query_only" and arg2 is None
            ):
                return sqlite3.SQLITE_OK
            return sqlite3.SQLITE_DENY

        connection.set_authorizer(authorize)
        connection.execute("BEGIN")
        yield connection
    finally:
        connection.close()


def _load(connection):
    tables = {r[0] for r in connection.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
    if "listings" not in tables:
        raise ValueError("Database has no listings table")
    rows = [dict(r) for r in connection.execute("SELECT * FROM listings ORDER BY id")]
    columns = {
        column[0] for column in connection.execute("SELECT * FROM listings LIMIT 0").description
    }
    required = {"id", "source", "source_listing_id", "title", "description", *FIELDS.values()}
    if not required <= columns:
        raise ValueError("Listings schema is missing required readiness columns")
    manual = []
    if "manual_listing_enrichments" in tables:
        manual = [
            dict(r)
            for r in connection.execute(
                "SELECT listing_id, parking_status, construction_year, condition "
                "FROM manual_listing_enrichments ORDER BY listing_id"
            )
        ]
    clusters = defaultdict(set)
    if "property_cluster_members" in tables:
        for r in connection.execute(
            "SELECT cluster_id, listing_id FROM property_cluster_members "
            "ORDER BY cluster_id, listing_id"
        ):
            clusters[r[0]].add(r[1])
    return rows, manual, clusters


def _manual_context(rows, manual, clusters):
    """Protect all member overrides, including stale nonrepresentative records.

    Runtime manual overlays resolve the raw-fact cluster representative. Readiness
    deliberately blocks a field if ANY member has an override: facts cannot move
    the representative and accidentally strand a verified override. This uses no
    new deduplication, scoring or canonical-owner inference.
    """
    related = {r["id"]: {r["id"]} for r in rows}
    for members in clusters.values():
        for listing_id in members:
            related.setdefault(listing_id, set()).update(members)
    manual_by_id = defaultdict(list)
    for record in manual:
        manual_by_id[record["listing_id"]].append(record)
    return {
        listing_id: [m for member in sorted(members) for m in manual_by_id[member]]
        for listing_id, members in related.items()
    }


def _missing(value):
    return value is None or isinstance(value, str) and value.strip().casefold() in {"", "unknown"}


def _value(value, field, *, manual=False):
    if field == "parking":
        if manual:
            return {"confirmed": True, "not_available": False, "unknown": None}.get(value)
        if value in (0, 1):
            return bool(value)
    return {"sqlite_blob_hex": value.hex()} if isinstance(value, bytes) else value


def _key(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False)


def evaluate(row, field, evidence, manual):
    current = _value(row[FIELDS[field]], field)
    direct = [e for e in evidence if e["confidence"] == "HIGH"]
    values = {_key(e["value"]): e["value"] for e in direct}
    overrides = [
        {
            "listing_id": m["listing_id"],
            "raw_value": _value(m[MANUAL_FIELDS[field]], "raw"),
            "value": _value(m[MANUAL_FIELDS[field]], field, manual=True),
        }
        for m in manual
        if m[MANUAL_FIELDS[field]] is not None
    ]
    conflicts = []
    proposed = None
    if overrides:
        disposition = "MANUAL_OVERRIDE_BLOCKED"
        for override in overrides:
            for e in direct:
                if e["value"] != override["value"]:
                    conflicts.append({"manual_override": override, "evidence": e})
        if len({_key(m["raw_value"]) for m in overrides}) > 1:
            conflicts.append({"reason": "Disagreeing manual overrides", "overrides": overrides})
    elif len(values) > 1 or (not _missing(current) and any(v != current for v in values.values())):
        disposition = "CONFLICT"
        conflicts = [{"current_value": current, "evidence": e} for e in direct]
    elif not _missing(current):
        disposition = "ALREADY_KNOWN"
    elif len(values) == 1:
        proposed = next(iter(values.values()))
        uncertain = [
            e
            for e in evidence
            if e["confidence"] == "LOW"
            and e["value"] is not None
            and e["value"] != proposed
            and (field != "year" or e["details"].get("year_kind") == "construction")
        ]
        disposition = "AMBIGUOUS" if uncertain else "PROPOSE"
        if uncertain:
            conflicts = [
                {"reason": "Uncertain contrary evidence", "evidence": e} for e in uncertain
            ]
            proposed = None
    else:
        disposition = "AMBIGUOUS" if evidence else "NO_EVIDENCE"
    payments = {e["details"].get("payment") for e in direct}
    if (
        field == "parking"
        and "included" in payments
        and payments
        & {
            "extra_paid",
            "quoted_price",
            "mandatory_extra_purchase",
        }
    ):
        conflicts.append(
            {"reason": "Conflicting included/extra-purchase parking evidence", "evidence": direct}
        )
        if not overrides:
            disposition, proposed = "CONFLICT", None
    if disposition == "PROPOSE" and any(e["extraction_rule"] == "input.invalid" for e in evidence):
        disposition, proposed = "AMBIGUOUS", None
    return {
        "listing_id": row["id"],
        "source": row["source"],
        "source_listing_id": row["source_listing_id"],
        "field": field,
        "current_value": current,
        "proposed_value": proposed,
        "disposition": disposition,
        "confidence": "HIGH" if disposition == "PROPOSE" else None,
        "evidence_type": sorted({e["evidence_type"] for e in evidence}),
        "evidence_summary": [e["excerpt"] for e in evidence],
        "extraction_rule": sorted({e["extraction_rule"] for e in evidence}),
        "evidence": evidence,
        "conflicting_evidence": conflicts,
        "manual_overrides": overrides,
    }


def analyze(
    database,
    *,
    as_of_year,
    fields=("parking", "year", "condition"),
    source=None,
    listing_ids=None,
    evidence_manifest=None,
):
    if not 1800 <= as_of_year <= 2200:
        raise ValueError("as_of_year must be between 1800 and 2200")
    if not fields or not set(fields) <= FIELDS.keys():
        raise ValueError("Unknown or empty readiness field selection")
    # All members must be available even when selecting one source/listing ID.
    with read_only_database(database) as connection:
        rows, manual, clusters = _load(connection)
    context = _manual_context(rows, manual, clusters)
    local, diagnostics = load_manifest(evidence_manifest, rows, as_of_year)
    blocked = {listing_id for d in diagnostics for listing_id in d.get("blocked_listing_ids", [])}
    selected = [
        r
        for r in rows
        if (source is None or r["source"] == source)
        and (listing_ids is None or r["id"] in listing_ids)
    ]
    candidates = []
    for row in selected:
        evidence = {name: [] for name in FIELDS}
        inputs = [
            (row.get(name), f"stored.{name}", {})
            for name in ("title", "description", "parking_description")
        ]
        for text, kind, reference in [*inputs, *local[row["id"]]]:
            if not text:
                continue
            if not isinstance(text, str):
                diagnostics.append(
                    {"listing_id": row["id"], "status": "INVALID", "error": f"Non-text {kind}"}
                )
                continue
            for name, facts in extract(text, kind, as_of_year).items():
                for fact in facts:
                    item = fact.to_dict()
                    item["details"].update(reference)
                    if item not in evidence[name]:
                        evidence[name].append(item)
        for name in fields:
            if row["id"] in blocked:
                evidence[name].append(
                    {
                        "value": None,
                        "evidence_type": "local_file_diagnostic",
                        "excerpt": "Invalid local evidence; review input diagnostics",
                        "extraction_rule": "input.invalid",
                        "confidence": "LOW",
                        "details": {},
                    }
                )
            candidates.append(evaluate(row, name, evidence[name], context[row["id"]]))
    candidates.sort(key=lambda c: (c["listing_id"], c["field"]))
    counts = Counter(c["disposition"] for c in candidates)
    source_counts = {}
    for name in sorted({r["source"] for r in selected}):
        subset = [c for c in candidates if c["source"] == name]
        source_counts[name] = {
            "evaluated_listings": sum(r["source"] == name for r in selected),
            "proposals": {
                f: sum(c["field"] == f and c["disposition"] == "PROPOSE" for c in subset)
                for f in fields
            },
            "dispositions": dict(sorted(Counter(c["disposition"] for c in subset).items())),
        }
    proposals = [c for c in candidates if c["disposition"] == "PROPOSE"]
    return {
        "schema_version": 1,
        "rules_version": 1,
        "as_of_year": as_of_year,
        "read_only": True,
        "database": str(Path(database).resolve()),
        "filters": {
            "fields": sorted(fields),
            "source": source,
            "listing_ids": sorted(listing_ids) if listing_ids is not None else None,
        },
        "summary": {
            "evaluated_listings": len(selected),
            "evaluated_fields": len(candidates),
            "dispositions": {d: counts[d] for d in DISPOSITIONS},
            "proposals": {f: sum(c["field"] == f for c in proposals) for f in fields},
            "conflicts_including_manual": sum(bool(c["conflicting_evidence"]) for c in candidates),
            "confidence": dict(sorted(Counter(c["confidence"] for c in proposals).items())),
            "proposal_evidence_types": dict(
                sorted(
                    Counter(
                        e["evidence_type"]
                        for c in proposals
                        for e in c["evidence"]
                        if e["confidence"] == "HIGH"
                    ).items()
                )
            ),
            "proposal_rules": dict(
                sorted(
                    Counter(
                        e["extraction_rule"]
                        for c in proposals
                        for e in c["evidence"]
                        if e["confidence"] == "HIGH"
                    ).items()
                )
            ),
            "sources": source_counts,
        },
        "local_evidence_diagnostics": diagnostics,
        "candidates": candidates,
    }


def render_markdown(report):
    summary = report["summary"]
    lines = [
        "# Enrichment readiness (read-only)",
        "",
        f"Database: `{report['database']}`; as-of year: {report['as_of_year']}.",
        f"Evaluated: {summary['evaluated_listings']} listings / "
        f"{summary['evaluated_fields']} fields.",
        "No facts applied. Evidence/confidence counts can overlap.",
        "",
        "| Disposition | Fields |",
        "| --- | ---: |",
    ]
    lines.extend(f"| {d} | {n} |" for d, n in summary["dispositions"].items())
    lines.extend(
        [
            "",
            "| Source | Listings | Parking | Year | Condition |",
            "| --- | ---: | ---: | ---: | ---: |",
        ]
    )
    for source, counts in summary["sources"].items():
        p = counts["proposals"]
        lines.append(
            f"| {source} | {counts['evaluated_listings']} | {p.get('parking', 0)} | "
            f"{p.get('year', 0)} | {p.get('condition', 0)} |"
        )
    lines.extend(
        [
            "",
            f"Confidence: `{json.dumps(summary['confidence'], sort_keys=True)}`.",
            f"Evidence types: `{json.dumps(summary['proposal_evidence_types'], sort_keys=True)}`.",
            "",
            "## Proposals and review cases",
            "",
        ]
    )
    for c in report["candidates"]:
        if c["disposition"] in {"NO_EVIDENCE", "ALREADY_KNOWN"}:
            continue
        lines.append(
            f"- DB {c['listing_id']} ({c['source']}) / {c['field']}: "
            f"**{c['disposition']}**; current `{_key(c['current_value'])}`, "
            f"proposed `{_key(c['proposed_value'])}`."
        )
        for e in c["evidence"]:
            excerpt = e["excerpt"].replace("|", "\\|").replace("`", "'")
            lines.append(
                f"  - [{e['confidence']}] {e['evidence_type']} / {e['extraction_rule']}: {excerpt}"
            )
        if c["manual_overrides"]:
            lines.append(f"  - Protected manual overrides: `{_key(c['manual_overrides'])}`.")
        if c["conflicting_evidence"]:
            lines.append(
                "  - Conflicting evidence retained in the JSON report; no replacement proposed."
            )
    if report["local_evidence_diagnostics"]:
        lines.extend(
            [
                "",
                "## Local-file diagnostics",
                "",
                "```json",
                json.dumps(report["local_evidence_diagnostics"], ensure_ascii=False, indent=2),
                "```",
            ]
        )
    return "\n".join(lines) + "\n"
