"""Controlled enrichment operator. Production writes require separate --execute authorization."""

import argparse
import json
import sys
import uuid
from pathlib import Path

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import enrichment_data as enrichment
from scripts import headless_remediation as headless
from scripts import remediation_data as data

PHASES = tuple("ENRICHMENT_APPLIED" if p == "CORRECTIONS_APPLIED" else p for p in headless.PHASES)


def load_plan(path):
    if path.name != "manifest.json":
        raise data.Stop("Use the sealed operation manifest.json")
    plan = headless.unseal(path)
    receipt = headless.unseal(path.parent / "plan-receipt.json")
    state = headless.unseal(path.parent / "state.json")
    if (
        receipt != {"operation_id": plan["operation_id"], "manifest_sha256": data.digest(plan)}
        or state["operation_id"] != plan["operation_id"]
        or state["manifest_sha256"] != data.digest(plan)
        or plan.get("kind") != "controlled-enrichment-73"
        or state["completed_phase"] not in PHASES
    ):
        raise data.Stop("Enrichment receipt/state binding mismatch")
    review = enrichment.load_review(Path(plan["reviewed_manifest"]), plan["reviewed_sha256"])
    expected = [enrichment.convert(e) for e in review["entries"]]
    if len(plan["entries"]) != len(expected) or any(
        any(actual.get(k) != v for k, v in entry.items())
        for actual, entry in zip(plan["entries"], expected, strict=True)
    ):
        raise data.Stop("Operation plan differs from fixed reviewed manifest")
    enrichment.validate_entries(plan["entries"])
    return path.parent, plan, state


def report(audit):
    return headless.report(
        audit,
        loader=load_plan,
        phases=PHASES,
        title="Controlled enrichment operation",
        scope_note="Only 73 reviewed enrichment fields plus necessary affected-record derived "
        "columns. No identity, cluster, event/history/outbox/buyer mutation or delivery.",
    )


def preview(root, database, reviewed, supplied_hash, *, revision_reader=headless.revision):
    root, database, reviewed = map(headless.trusted_path, (root, database, reviewed))
    if database != root / "data/property_radar.db":
        raise data.Stop("Database must match explicit production root")
    review = enrichment.load_review(reviewed, supplied_hash)
    if Path(review["production_root"]) != root:
        raise data.Stop("Reviewed production root mismatch")
    revision = revision_reader(root)
    headless.shared_config_inactive(root)
    with data.readonly(database) as connection:
        data.shared_inactive(connection)
        baseline = data.snapshot(connection)
        entries = enrichment.revalidate(
            connection, [enrichment.convert(e) for e in review["entries"]]
        )
        derived, diagnostic = enrichment.derived_state(
            connection, entries, root / "config/search_profile.yaml", headless.utc()
        )
    return {
        "reviewed_sha256": supplied_hash,
        "approved_count": 73,
        "field_counts": enrichment.COUNTS,
        "production_revision": revision,
        "baseline": baseline,
        "entries": entries,
        "derived": derived,
        "diagnostic": diagnostic,
        "drift": "NONE; all 73 guards matched",
    }


def plan(
    root,
    database,
    reviewed,
    supplied_hash,
    audit,
    *,
    revision_reader=headless.revision,
    tool_reader=headless.tool_identity,
):
    audit = headless.trusted_path(audit)
    if audit == root or root in audit.parents or reviewed.parent == audit:
        raise data.Stop("Use a fresh external operation audit, not the original review directory")
    projected = preview(root, database, reviewed, supplied_hash, revision_reader=revision_reader)
    payload = {
        "version": 1,
        "kind": "controlled-enrichment-73",
        "operation_id": str(uuid.uuid4()),
        "generated_at": headless.utc(),
        "production_root": str(root),
        "database": str(database),
        "reviewed_manifest": str(reviewed),
        "reviewed_sha256": supplied_hash,
        "production_revision": projected["production_revision"],
        "tool": tool_reader(),
        "profile_sha256": data.file_hash(root / "config/search_profile.yaml"),
        "baseline": projected["baseline"],
        "entries": projected["entries"],
        "evidence_paths": [],
    }
    audit.mkdir(parents=True, exist_ok=False)
    headless.seal(audit / "manifest.json", payload)
    headless.seal(
        audit / "plan-receipt.json",
        {"operation_id": payload["operation_id"], "manifest_sha256": data.digest(payload)},
    )
    headless.seal(
        audit / "state.json",
        {
            "version": 1,
            "operation_id": payload["operation_id"],
            "phase": "PREFLIGHT",
            "completed_phase": "PREFLIGHT",
            "session_id": None,
            "safe_achieved": False,
            "transaction_committed": False,
            "manifest_sha256": data.digest(payload),
            "updated_at": headless.utc(),
            "artifacts": {},
            "last_stop": None,
        },
    )
    headless.seal(audit / "dry-run.json", projected)
    report(audit)
    return audit / "manifest.json"


class Runner(headless.Runner):
    def __init__(self, manifest, maintenance, **options):
        super().__init__(
            manifest,
            maintenance,
            plan_loader=load_plan,
            reporter=report,
            engine=enrichment,
            phases=PHASES,
            **options,
        )

    def fresh_entries(self, connection, current):
        index = PHASES.index(self.state["completed_phase"])
        if index >= PHASES.index("TRANSACTION_PENDING"):
            expected = self.read_artifact("rehearsal")["snapshot"]
            if current == expected:
                self.check_applied(connection)
                return self.plan["entries"]
            if index >= PHASES.index("EXIT_COMPLETED"):
                # Normal online monitoring can update observation timestamps after exit.
                self.check_applied(connection)
                return self.plan["entries"]
        return enrichment.revalidate(connection, self.plan["entries"])

    def check_applied(self, connection):
        rows = {r["id"]: r for r in data.rows(connection, "listings")}
        for entry in self.plan["entries"]:
            row = rows.get(entry["listing_id"])
            if (
                not row
                or row[entry["field"]] != entry["new"]
                or row["source"] != entry["source"]
                or row["source_listing_id"] != entry["source_listing_id"]
                or row["url"] != entry["review"]["expected_url"]
            ):
                raise data.Stop("Applied enrichment/identity drift; keep protective state")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "command", choices=("dry-run", "plan", "execute", "resume", "status", "report")
    )
    parser.add_argument("--production-root", required=True, type=Path)
    parser.add_argument("--database", type=Path)
    parser.add_argument("--reviewed-manifest", type=Path)
    parser.add_argument("--reviewed-sha256", default=enrichment.REVIEW_SHA256)
    parser.add_argument("--audit-dir", type=Path)
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args(argv)
    try:
        root = headless.trusted_path(args.production_root)
        if args.command in {"dry-run", "plan"}:
            if args.execute or args.database is None or args.reviewed_manifest is None:
                raise data.Stop(
                    "Read-only planning requires explicit DB/review paths and no --execute"
                )
            if args.command == "dry-run":
                print(
                    json.dumps(
                        preview(root, args.database, args.reviewed_manifest, args.reviewed_sha256),
                        indent=2,
                    )
                )
            else:
                if args.audit_dir is None:
                    raise data.Stop("Fresh external audit required")
                print(
                    plan(
                        root,
                        args.database,
                        args.reviewed_manifest,
                        args.reviewed_sha256,
                        args.audit_dir,
                    )
                )
        else:
            if args.manifest is None:
                raise data.Stop("Sealed operation manifest required")
            audit, value, state = load_plan(args.manifest)
            if Path(value["production_root"]) != root:
                raise data.Stop("CLI production root differs from sealed operation")
            if args.command in {"status", "report"}:
                if args.execute:
                    raise data.Stop("Status/report cannot execute")
                print(json.dumps(state if args.command == "status" else report(audit), indent=2))
            else:
                if not args.execute:
                    raise data.Stop("Separate authorization and explicit --execute required")
                if headless.TOOL_ROOT.resolve() != root.resolve():
                    raise data.Stop("Execute only with the deployed production-root tool")
                Runner(args.manifest, headless.Maintenance(root)).run(
                    execute=True, resume=args.command == "resume"
                )
        return 0
    except (data.Stop, OSError, ValueError, KeyError, TypeError) as error:
        print(
            "Enrichment stopped: "
            + (str(error) if isinstance(error, data.Stop) else type(error).__name__),
            file=sys.stderr,
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
