"""Fixed reviewed enrichment scope; no ingestion, repository or delivery calls."""

import json

from scripts import headless_remediation as headless
from scripts import remediation_data as data

REVIEW_SHA256 = "e68e4a558dec0fb84c3509d650e4972ade3306bf14bc1bd87db0971b12f3e50b"
REVIEW_ENTRIES_SHA256 = "3bfec0da42b909bd0142ab35b17e1074600e498d349276ab0863ffe611976d95"
FIELDS = {"parking": "has_parking", "year": "construction_year", "condition": "condition"}
MANUAL = {"parking": "parking_status", "year": "construction_year", "condition": "condition"}
COUNTS = {"parking": 33, "year": 13, "condition": 27}
CONDITIONS = {"modern", "fully_renovated", "needs_renovation", "developer_standard"}


def missing(value):
    return value is None or isinstance(value, str) and value.strip().casefold() in {"", "unknown"}


def validate_review(entry):
    required = {
        "listing_id",
        "source",
        "source_listing_id",
        "expected_url",
        "field",
        "target_column",
        "expected_current_value",
        "proposed_value",
        "evidence_type",
        "evidence_summary",
        "extraction_rule",
        "confidence",
        "evidence",
        "evidence_state_guard",
        "manual_state_guard",
        "cluster_state_guard",
        "conflicting_evidence",
        "review_disposition",
        "reviewer_rationale",
    }
    if not required <= entry.keys() or entry["review_disposition"] != "APPROVE":
        raise data.Stop("Missing reviewed guards or non-APPROVE entry")
    field = entry["field"]
    if (
        field not in FIELDS
        or entry["target_column"] != FIELDS[field]
        or not missing(entry["expected_current_value"])
        or entry["confidence"] != "HIGH"
        or entry["conflicting_evidence"]
        or not entry["reviewer_rationale"]
    ):
        raise data.Stop("Invalid reviewed field/value/evidence semantics")
    high = [e for e in entry["evidence"] if e.get("confidence") == "HIGH"]
    if not high or any(e.get("value") != entry["proposed_value"] for e in high):
        raise data.Stop("Missing or conflicting reviewed evidence")
    if field == "parking":
        if entry["proposed_value"] is not True or not entry.get("reviewed_parking_metadata"):
            raise data.Stop("Parking fact/payment metadata missing")
        if any(e["extraction_rule"] != "parking.offer_attached" for e in high):
            raise data.Stop("Parking is not property-attached evidence")
        if update := entry.get("parking_description_update"):
            quote = "\n".join(dict.fromkeys(e["excerpt"] for e in high))
            if (
                set(update) != {"expected_old", "new"}
                or not missing(update["expected_old"])
                or update["new"] != quote
            ):
                raise data.Stop("Parking metadata must preserve the exact reviewed quote")
    elif entry.get("parking_description_update"):
        raise data.Stop("Parking metadata requires a reviewed parking fact")
    if field == "year":
        year = entry["proposed_value"]
        if (
            type(year) is not int
            or not 1800 <= year <= 2026
            or any(
                e["details"].get("year_kind") != "construction"
                or e["details"].get("planned") is not False
                or e["details"].get("future") is not False
                for e in high
            )
        ):
            raise data.Stop("Construction year semantics invalid")
    elif field == "condition" and (entry["proposed_value"] not in CONDITIONS or any(
        e["extraction_rule"] != "condition.explicit_phrase" for e in high
    )):
        raise data.Stop("Condition semantics invalid")
    evidence = entry["evidence_state_guard"]
    manual = entry["manual_state_guard"]
    cluster = entry["cluster_state_guard"]
    if (
        set(evidence.get("columns", [])) != {"title", "description", "parking_description"}
        or not evidence.get("sha256")
        or evidence.get("require_same_assertion_scope") is not True
        or manual.get("require_no_target_override_on_any_member") is not True
        or not manual.get("member_states")
        or not {"cluster_ids", "member_listing_ids", "membership_rows_sha256", "known_target_facts"}
        <= cluster.keys()
        or cluster.get("require_membership_and_target_facts_unchanged") is not True
        or cluster.get("no_member_or_representative_write") is not True
    ):
        raise data.Stop("Missing explicit evidence/manual/cluster guards")


def load_review(path, supplied_hash):
    if supplied_hash != REVIEW_SHA256 or data.file_hash(path) != supplied_hash:
        raise data.Stop("Reviewed manifest SHA-256 mismatch")
    value = headless.read_json(path)
    if data.canonical(value) != path.read_bytes():
        raise data.Stop("Reviewed manifest is not canonical")
    entries = value.get("entries", [])
    if len(entries) != 73 or len({(e.get("listing_id"), e.get("field")) for e in entries}) != 73:
        raise data.Stop("Exactly 73 unique APPROVE entries required")
    for entry in entries:
        validate_review(entry)
    counts = {f: sum(e["field"] == f for e in entries) for f in FIELDS}
    if counts != COUNTS:
        raise data.Stop("Reviewed field counts mismatch")
    return value


def convert(review):
    return {
        "listing_id": review["listing_id"],
        "source": review["source"],
        "source_listing_id": review["source_listing_id"],
        "field": review["target_column"],
        "expected_old": review["expected_current_value"],
        "new": review["proposed_value"],
        "disposition": "APPLY",
        "confidence": "HIGH",
        "evidence": review["evidence"],
        "review": review,
    }


def validate_rule(entry):
    review = entry.get("review", {})
    validate_review(review)
    if any(entry.get(k) != v for k, v in convert(review).items()):
        raise data.Stop("Executable entry differs from reviewed row")


def validate_entries(
    entries, *, review_sha256=None, required_count=73, expected_counts=None,
):
    review_sha256 = REVIEW_ENTRIES_SHA256 if review_sha256 is None else review_sha256
    expected_counts = COUNTS if expected_counts is None else expected_counts
    if (
        not entries or len(entries) != required_count
        or len({(e["listing_id"], e["field"]) for e in entries}) != required_count
    ):
        raise data.Stop("Executable count mismatch")
    for entry in entries:
        validate_rule(entry)
    if data.digest([e["review"] for e in entries]) != review_sha256:
        raise data.Stop("Executable rows differ from the exact sealed review")
    if {f: sum(e["review"]["field"] == f for e in entries) for f in FIELDS} != expected_counts:
        raise data.Stop("Executable field counts mismatch")


def revalidate(connection, entries, evidence_paths=(), **review_scope):
    """Any drift aborts all rows. No skip/already-correct conversion."""
    validate_entries(entries, **review_scope)
    listings = {r["id"]: r for r in data.rows(connection, "listings")}
    manual = {r["listing_id"]: r for r in data.rows(connection, "manual_listing_enrichments")}
    memberships = sorted(
        data.rows(connection, "property_cluster_members"),
        key=lambda r: (r["cluster_id"], r["listing_id"]),
    )
    overlays = data.overrides(connection)
    result = []
    for entry in entries:
        review = entry["review"]
        for evidence in review["evidence"]:
            reference = evidence.get("details", {})
            if reference.get("file") and (
                data.file_hash(reference["file"]) != reference.get("sha256")
            ):
                raise data.Stop("Reviewed local evidence file drift")
        row = listings.get(entry["listing_id"])
        if (
            not row
            or row["source"] != entry["source"]
            or row["source_listing_id"] != entry["source_listing_id"]
            or row["url"] != review["expected_url"]
        ):
            raise data.Stop("Listing identity/source drift")
        if row[entry["field"]] != entry["expected_old"] or not missing(row[entry["field"]]):
            raise data.Stop("Expected-old-value drift; do not skip approved rows")
        columns = review["evidence_state_guard"]["columns"]
        if (
            data.digest({f: row.get(f) for f in columns})
            != review["evidence_state_guard"]["sha256"]
        ):
            raise data.Stop("Evidence binding drift/conflict")
        cluster = review["cluster_state_guard"]
        cluster_ids = sorted(
            {m["cluster_id"] for m in memberships if m["listing_id"] == entry["listing_id"]}
        )
        members = [m for m in memberships if m["cluster_id"] in cluster_ids]
        related = sorted({entry["listing_id"], *(m["listing_id"] for m in members)})
        if (
            cluster_ids != cluster["cluster_ids"]
            or related != cluster["member_listing_ids"]
            or data.digest(members) != cluster["membership_rows_sha256"]
        ):
            raise data.Stop("Cluster membership drift")
        states = [
            {
                "listing_id": i,
                "row_present": i in manual,
                "row_sha256": data.digest(manual[i]) if i in manual else None,
                "target_override_present": i in manual
                and manual[i][MANUAL[review["field"]]] is not None,
            }
            for i in related
        ]
        if (
            any(s["target_override_present"] for s in states)
            or states != review["manual_state_guard"]["member_states"]
        ):
            raise data.Stop("Listing/cluster manual override state drift")
        facts = [
            {"listing_id": i, "value": listings[i][entry["field"]]}
            for i in related
            if not missing(listings[i][entry["field"]])
        ]
        if facts != cluster["known_target_facts"] or any(f["value"] != entry["new"] for f in facts):
            raise data.Stop("Known structured cluster fact drift/conflict")
        result.append(
            entry
            | {
                "context_hash": data.context_hash(row),
                "override_hash": data.digest(overlays.get(row["id"])),
            }
        )
    return result


def derived_state(connection, entries, profile_path, scored_at):
    updates, diagnostics = data.derived_state(
        connection, _with_parking_quotes(entries), profile_path, scored_at,
        score_fields=set(FIELDS.values()),
    )
    rows = {r["id"]: r for r in data.rows(connection, "listings")}
    # Do not refresh timestamps or rewrite serialization alone when scores are unchanged.
    changed = []
    for item in updates:

        def semantic(value, field):
            if field in {"scoring_reasons", "scoring_cautions"} and isinstance(value, str):
                return json.loads(value)
            return value

        meaningful = any(
            semantic(item["old"][f], f) != semantic(item["new"][f], f)
            for f in item["new"]
            if f != "opportunity_scored_at"
        )
        if meaningful:
            changed.append(item)
    for diagnostic in diagnostics:
        listing_id = diagnostic["listing_id"]
        update = next((u for u in updates if u["listing_id"] == listing_id), None)
        diagnostic["old_reasons"] = rows[listing_id]["scoring_reasons"]
        diagnostic["new_reasons"] = update["new"]["scoring_reasons"]
        diagnostic["derived_write_required"] = any(u["listing_id"] == listing_id for u in changed)
    return changed, diagnostics


def _with_parking_quotes(entries):
    """Optional missing quote metadata, sealed with its reviewed parking fact."""
    result = []
    for entry in entries:
        validate_rule(entry)
        result.append(entry)
        if update := entry["review"].get("parking_description_update"):
            result.append(entry | {"field": "parking_description", **{
                "expected_old": update["expected_old"], "new": update["new"],
            }})
    return result


def _validate_executable(entry):
    if entry["field"] == "parking_description":
        review = entry["review"]
        update = review.get("parking_description_update", {})
        if (
            review["field"] != "parking"
            or entry["expected_old"] != update.get("expected_old")
            or entry["new"] != update.get("new")
        ):
            raise data.Stop("Unreviewed parking quote mutation")
        entry = entry | {"field": "has_parking", "expected_old": review["expected_current_value"],
                         "new": review["proposed_value"]}
    validate_rule(entry)


def correction_engine(
    path, entries, derived, baseline, expected=None, fault=lambda _: None, **review_scope,
):
    """Reuse the guarded engine for an explicitly sealed, separately reviewed batch.

    Defaults retain the original fixed 73-fact authorization. A new batch must
    supply its exact review digest, field counts and unique fact count together.
    No discovery, approval, maintenance or delivery is performed here.
    """
    validate_entries(entries, **review_scope)
    executable = _with_parking_quotes(entries)
    return data.correction_engine(
        path,
        executable,
        derived,
        baseline,
        expected,
        fault,
        validator=_validate_executable,
        revalidator=lambda c: revalidate(c, entries, **review_scope),
        required_change_count=len(executable),
    )
