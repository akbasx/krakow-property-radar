"""Two-stage offline remediation operator. Production mutation requires --execute."""

import argparse
import json
import os
import subprocess
import sys
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import maintenance as ops
from scripts import maintenance_session as sessions
from scripts import remediation_data as data

PHASES = (
    "PREFLIGHT",
    "PLAN_VALIDATED",
    "ENTER_PENDING",
    "MAINTENANCE_ENTERED",
    "SAFE_VERIFIED",
    "BACKUP_VERIFIED",
    "FROZEN_MANIFEST_VERIFIED",
    "REHEARSAL_PASSED",
    "TRANSACTION_PENDING",
    "CORRECTIONS_APPLIED",
    "POST_AUDIT_PASSED",
    "EXIT_PENDING",
    "EXIT_COMPLETED",
    "HEALTH_VERIFIED",
    "COMPLETE",
)
TOOL_ROOT = Path(__file__).resolve().parents[1]
MAX_PLAN_AGE = timedelta(hours=24)
SAFE_MESSAGE = (
    "HEADLESS EXECUTION BLOCKED: Close VS Code completely and retry from standalone Command Prompt."
)


def utc():
    return datetime.now(UTC).isoformat()


def git(root, *args):
    return subprocess.check_output(
        ["git", "-C", str(root), *args], text=True, stderr=subprocess.DEVNULL
    ).strip()


def revision(root):
    if git(root, "branch", "--show-current") != "main" or git(root, "status", "--porcelain"):
        raise data.Stop("Production must be clean main")
    rev = git(root, "rev-parse", "HEAD")
    if rev != git(root, "rev-parse", "origin/main"):
        raise data.Stop("Production main differs from origin/main")
    git_dir = Path(git(root, "rev-parse", "--absolute-git-dir"))
    markers = (
        "MERGE_HEAD",
        "REBASE_HEAD",
        "CHERRY_PICK_HEAD",
        "REVERT_HEAD",
        "BISECT_START",
        "rebase-merge",
        "rebase-apply",
        "sequencer",
        "index.lock",
    )
    if any((git_dir / name).exists() for name in markers):
        raise data.Stop("Unfinished Git operation")
    return rev


def tool_identity():
    files = [
        *sorted((TOOL_ROOT / "scripts").glob("*.py")),
        *sorted((TOOL_ROOT / "app").rglob("*.py")),
    ]
    return {
        "revision": git(TOOL_ROOT, "rev-parse", "HEAD"),
        "code_hash": data.digest({str(p.relative_to(TOOL_ROOT)): data.file_hash(p) for p in files}),
    }


def trusted_path(path):
    path = Path(path)
    if not path.is_absolute() or not sessions.plain_path(path):
        raise data.Stop("Absolute unredirected local paths required")
    return path


def read_json(path):
    def unique(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                raise data.Stop("Duplicate JSON metadata key")
            value[key] = item
        return value

    trusted_path(path)
    return json.loads(Path(path).read_text(encoding="utf-8"), object_pairs_hook=unique)


def atomic(path, value):
    trusted_path(path)
    sessions.atomic_json(path, value)


def seal(path, payload):
    atomic(path, {"payload": payload, "sha256": data.digest(payload)})


def unseal(path):
    envelope = read_json(path)
    if set(envelope) != {"payload", "sha256"} or (
        envelope["sha256"] != data.digest(envelope["payload"])
    ):
        raise data.Stop(
            "Artifact hash mismatch; regenerate/review plan or inspect recovery evidence"
        )
    return envelope["payload"]


def shared_config_inactive(root):
    # Inspect only presence; never serialize .env contents, IDs, labels or tokens.
    from dotenv import dotenv_values

    values = dotenv_values(root / ".env")
    keys = ("TELEGRAM_ALLOWED_USER_IDS", "TELEGRAM_PRIMARY_BUYER_ID", "TELEGRAM_BUYER_LABELS")
    if any(str(os.environ.get(key, values.get(key) or "")).strip() for key in keys):
        raise data.Stop("Shared Buyer configuration requested; strict policy refuses")


def plan(
    root, database, audit, evidence_paths=(), *, revision_reader=revision, tool_reader=tool_identity
):
    root, database, audit = map(trusted_path, (root, database, audit))
    if database != root / "data/property_radar.db" or audit == root or root in audit.parents:
        raise data.Stop("Database must match maintenance root; audit must be outside production")
    evidence_paths = [str(trusted_path(path)) for path in evidence_paths]
    rev, tool = revision_reader(root), tool_reader()
    shared_config_inactive(root)
    with data.readonly(database) as connection:
        baseline = data.snapshot(connection)
        data.shared_inactive(connection)
        entries = data.proposals(connection, evidence_paths)
    profile = root / "config/search_profile.yaml"
    payload = {
        "version": 1,
        "operation_id": str(uuid.uuid4()),
        "generated_at": utc(),
        "production_root": str(root),
        "database": str(database),
        "production_revision": rev,
        "tool": tool,
        "database_fingerprint": data.digest(
            {
                "path": str(database),
                "schema": baseline["schema_hash"],
                "identity": baseline["identity_hash"],
            }
        ),
        "baseline": baseline,
        "profile_sha256": data.file_hash(profile),
        "evidence_paths": evidence_paths,
        "entries": entries,
        "street_location": "DEFER_NO_EVIDENCE: zero authorized corrections",
        "scope": "OLX 1122 price; Otodom 1205/1294 condition; exact Krakow alias only",
    }
    audit.mkdir(parents=True, exist_ok=False)
    seal(audit / "manifest.json", payload)
    # Separate anchor catches an accidental edit/re-hash of just the manifest.
    seal(
        audit / "plan-receipt.json",
        {"operation_id": payload["operation_id"], "manifest_sha256": data.digest(payload)},
    )
    state = {
        "version": 1,
        "operation_id": payload["operation_id"],
        "phase": "PREFLIGHT",
        "completed_phase": "PREFLIGHT",
        "session_id": None,
        "safe_achieved": False,
        "transaction_committed": False,
        "manifest_sha256": data.digest(payload),
        "updated_at": utc(),
        "artifacts": {},
        "last_stop": None,
    }
    seal(audit / "state.json", state)
    report(audit)
    return audit / "manifest.json"


def load_plan(manifest):
    manifest = trusted_path(manifest)
    if manifest.name != "manifest.json":
        raise data.Stop("Use the original generated audit manifest.json")
    audit = manifest.parent
    value = unseal(manifest)
    receipt, state = unseal(audit / "plan-receipt.json"), unseal(audit / "state.json")
    if (
        value["version"] != 1
        or receipt["operation_id"] != value["operation_id"]
        or (
            state["operation_id"] != value["operation_id"]
            or receipt["manifest_sha256"] != data.digest(value)
            or state["manifest_sha256"] != data.digest(value)
            or state["completed_phase"] not in PHASES
        )
    ):
        raise data.Stop("Plan receipt/state binding mismatch")
    for entry in value["entries"]:
        if entry["disposition"] == "APPLY":
            data.validate_rule(entry)
            if not entry.get("evidence") or entry.get("confidence") != "HIGH":
                raise data.Stop("APPLY entry has no evidence")
    return audit, value, state


class MutationGuard:
    """Reinspect using the unchanged classifier immediately before task mutations."""

    def __init__(self, backend, root, on_entry):
        self.backend, self.root, self.on_entry = backend, root, on_entry
        self.entering = False

    def snapshot(self):
        snapshot = self.backend.snapshot()
        if self.entering:
            # Existing run_session observes again under its control gate, before
            # publication. Refuse a newly observed blocker at that boundary too.
            session, barrier, error = sessions.SessionStore(self.root).read()
            if error:
                raise data.Stop("Entry session metadata could not be inspected")
            if barrier and session:
                self.on_entry(session)
            self.check(snapshot)
        return snapshot

    def check(self, snapshot):
        if any(p.get("name", "").lower() == "code.exe" for p in snapshot["processes"]):
            raise data.Stop(SAFE_MESSAGE)
        result = ops.report(snapshot, str(self.root), base_executables=ops.runtime_bases(self.root))
        if result["ambiguous_processes"]:
            raise data.Stop(SAFE_MESSAGE)
        if (
            result["stale_processes"]
            or result["duplicates"]
            or snapshot.get("errors")
            or snapshot.get("extra_tasks")
        ):
            raise data.Stop("Fresh process/task mutation inspection refused")

    def before(self):
        self.check(self.snapshot())
        if self.entering:
            session, barrier, error = sessions.SessionStore(self.root).read()
            if error or not barrier or not session:
                raise data.Stop("Entry session publication could not be verified")
            self.on_entry(session)

    def set_task_enabled(self, name, enabled):
        if name == ops.SPECS[-1].name and enabled:
            raise data.Stop("Daily Top Picks enablement is prohibited")
        self.before()
        self.backend.set_task_enabled(name, enabled)

    def stop_task(self, name):
        self.before()
        self.backend.stop_task(name)

    def start_task(self, name):
        if name == ops.SPECS[-1].name:
            raise data.Stop("Daily Top Picks start is prohibited")
        self.before()
        self.backend.start_task(name)

    def terminate(self, worker):
        raise data.Stop("Runner never authorizes process termination")


class Maintenance:
    """Same-process adapter: observer chain exemption is existing policy, unchanged."""

    def __init__(self, root, backend=None, **options):
        self.root = root
        self.entry_listener = lambda _: None
        self.backend = MutationGuard(
            backend or ops.WindowsBackend(root), root, lambda session: self.entry_listener(session)
        )
        self.options = options

    def call(self, command, **kwargs):
        self.backend.entering = command in {"enter", "recover"} and kwargs.get("execute", False)
        return sessions.run_session(
            self.backend,
            command,
            self.root,
            base_executables=ops.runtime_bases(self.root),
            **self.options,
            **kwargs,
        )


class Runner:
    def __init__(
        self,
        manifest,
        maintenance,
        *,
        revision_reader=revision,
        tool_reader=tool_identity,
        fault=lambda _: None,
        health_seconds=60,
        sleep=time.sleep,
        plan_loader=load_plan,
        reporter=None,
        engine=data,
        phases=PHASES,
    ):
        self.engine, self.phases = engine, phases
        self.applied_phase = phases[PHASES.index("CORRECTIONS_APPLIED")]
        self.reporter = reporter or report
        self.audit, self.plan, self.state = plan_loader(manifest)
        self.root = trusted_path(self.plan["production_root"])
        self.database = trusted_path(self.plan["database"])
        if self.database != self.root / "data/property_radar.db" or (
            self.audit == self.root or self.root in self.audit.parents
        ):
            raise data.Stop("Plan paths do not match protected production root")
        self.maintenance = maintenance
        if Path(maintenance.root) != self.root:
            raise data.Stop("Maintenance backend root differs from the protected plan root")
        self.maintenance.entry_listener = self.entry_published
        self.revision_reader, self.tool_reader = revision_reader, tool_reader
        self.fault, self.health_seconds, self.sleep = fault, health_seconds, sleep

    def entry_published(self, session):
        existing = self.state["session_id"]
        if existing and existing != session["session_id"]:
            raise data.Stop("Conflicting session at entry mutation")
        if existing:
            return
        self.state["session_id"] = session["session_id"]
        self.save()

    def save(self):
        self.state["updated_at"] = utc()
        seal(self.audit / "state.json", self.state)
        self.reporter(self.audit)

    def phase(self, phase, **values):
        self.state.update(phase=phase, completed_phase=phase, last_stop=None, **values)
        self.save()
        print(f"Audit: {self.audit}\nPhase: {phase}", flush=True)
        self.fault(phase)

    def artifact(self, name, payload):
        seal(self.audit / (name + ".json"), payload)
        self.state["artifacts"][name] = data.digest(payload)
        self.save()
        return payload

    def read_artifact(self, name):
        value = unseal(self.audit / (name + ".json"))
        if self.state["artifacts"].get(name) != data.digest(value):
            raise data.Stop("Durable execution artifact changed or not recorded")
        return value

    def inspect(self):
        result, _ = self.maintenance.call("status")
        self.artifact("latest-maintenance", result)
        if result.get("ambiguous_processes"):
            raise data.Stop(SAFE_MESSAGE)
        if any(
            p.get("name", "").lower() == "code.exe"
            for p in self.maintenance.backend.snapshot()["processes"]
        ):
            raise data.Stop(SAFE_MESSAGE)
        if (
            result.get("inspection_errors")
            or result.get("unknown_restart_tasks")
            or (
                result.get("stale_processes")
                or result.get("duplicates")
                or not result.get("installation_verified")
            )
        ):
            raise data.Stop("Maintenance visibility/installation/runtime blockers remain")
        daily = next(t for t in result["tasks"] if t["name"] == ops.SPECS[-1].name)
        if daily["enabled"] or daily["state"] != "Disabled" or daily["worker_trees"]:
            raise data.Stop("Daily Top Picks must remain disabled and inactive")
        return result

    def safe(self):
        result, code = self.maintenance.call("verify")
        self.artifact("latest-maintenance", result)
        if (
            code != 0
            or not result.get("safe_for_db_maintenance")
            or (
                not result.get("maintenance_session")
                or result["maintenance_session"]["session_id"] != self.state["session_id"]
            )
        ):
            raise data.Stop("NOT SAFE FOR DB MAINTENANCE; keep the barrier protective")
        return result

    def preflight(self, *, new_operation):
        if self.revision_reader(self.root) != self.plan["production_revision"] or (
            self.tool_reader() != self.plan["tool"]
        ):
            raise data.Stop("Production/tool revision changed; review and regenerate plan")
        if data.file_hash(self.root / "config/search_profile.yaml") != self.plan["profile_sha256"]:
            raise data.Stop("Scoring profile changed")
        age = datetime.now(UTC) - datetime.fromisoformat(self.plan["generated_at"])
        if new_operation and (age < timedelta(0) or age > MAX_PLAN_AGE):
            raise data.Stop("Plan expired or future-dated; regenerate and review")
        shared_config_inactive(self.root)
        with data.readonly(self.database) as connection:
            current = data.snapshot(connection)
            data.shared_inactive(connection)
            if current["schema_hash"] != self.plan["baseline"]["schema_hash"]:
                raise data.Stop("Production schema changed")
            checked = self.fresh_entries(connection, current)
        self.artifact("fresh-preflight", {"baseline": current, "entries": checked})
        result = self.inspect()
        if new_operation and (
            result.get("barrier_active")
            or result.get("recovery_required")
            or result.get("pending_exit_journals")
        ):
            raise data.Stop("Existing maintenance operation conflicts; inspect exact session")
        return result

    def fresh_entries(self, connection, current):
        return self.engine.revalidate(connection, self.plan["entries"], self.plan["evidence_paths"])

    def backup_verified(self):
        info = self.read_artifact("backup")
        path = self.audit / "production-backup.db"
        if (
            info["path"] != str(path)
            or not path.is_file()
            or data.file_hash(path) != info["sha256"]
        ):
            raise data.Stop("Verified backup missing or changed; keep maintenance")
        if data.capture(path) != info["snapshot"]:
            raise data.Stop("Backup logical verification failed")
        return info

    def reconcile_session(self, result):
        session_id = self.state["session_id"]
        active = result.get("maintenance_session")
        if not session_id:
            if result.get("barrier_active") or result.get("pending_exit_journals"):
                raise data.Stop(
                    "Entry interrupted before session ID capture; do not adopt an unknown session. "
                    "Inspect maintenance status/recover with its exact ID after operator review"
                )
            return
        if active and active["session_id"] != session_id:
            raise data.Stop("Conflicting maintenance session; no mutation permitted")
        if not active:
            journal = sessions.SessionStore(self.root).archived(session_id)
            if journal["phase"] not in {"released", "closed"}:
                raise data.Stop("Session cannot be reconciled")
            if self.phases.index(self.state["completed_phase"]) < self.phases.index(
                "POST_AUDIT_PASSED"
            ):
                raise data.Stop(
                    "Barrier released before proven post-audit; operator review required"
                )
        elif result.get("stale_session"):
            raise data.Stop(
                "Stale maintenance session requires explicit reviewed maintenance recovery"
            )

    def run(self, *, execute=False, resume=False):
        # Preview/status do not acquire gates or write audit state.
        if not execute:
            result, _ = self.maintenance.call("status")
            if result.get("ambiguous_processes"):
                raise data.Stop(SAFE_MESSAGE)
            print(
                f"Audit: {self.audit}\nPhase: {self.state['phase']}\n"
                "DRY RUN: no task/process/DB changes; --execute is required"
            )
            return
        try:
            if not resume and self.state["completed_phase"] != "PREFLIGHT":
                raise data.Stop("Operation already started; use resume --execute")
            result = self.preflight(new_operation=self.state["session_id"] is None)
            if resume:
                self.reconcile_session(result)
            index = self.phases.index(self.state["completed_phase"])
            if index >= self.phases.index("EXIT_COMPLETED"):
                journal = sessions.SessionStore(self.root).archived(self.state["session_id"])
                if result.get("barrier_active") or not sessions.runtime_restored(result, journal):
                    raise data.Stop("Current restored task/process policy is no longer healthy")
                self.health_sample()
            if index < self.phases.index("PLAN_VALIDATED"):
                self.phase("PLAN_VALIDATED")
            if index < self.phases.index("MAINTENANCE_ENTERED"):
                if self.state["session_id"]:
                    result, code = self.maintenance.call(
                        "recover", execute=True, session_id=self.state["session_id"]
                    )
                else:
                    dry, code = self.maintenance.call("enter")
                    self.artifact("enter-dry-run", dry)
                    if code != 0:
                        raise data.Stop("Maintenance entry dry-run refused")
                    self.phase("ENTER_PENDING")
                    result, code = self.maintenance.call("enter", execute=True)
                session = result.get("maintenance_session")
                if session:
                    # Persist ID before checking result or executing any other operation.
                    self.state["session_id"] = session["session_id"]
                    self.save()
                self.artifact("enter-result", result)
                if code != 0:
                    raise data.Stop(
                        "Maintenance entry blocked; inspect/recover exact session; no DB writes"
                    )
                self.phase("MAINTENANCE_ENTERED")
            if index < self.phases.index("EXIT_PENDING"):
                self.safe()
            if index < self.phases.index("SAFE_VERIFIED"):
                self.phase("SAFE_VERIFIED", safe_achieved=True)
            if index < self.phases.index("BACKUP_VERIFIED"):
                target = self.audit / "production-backup.db"
                if "backup" in self.state["artifacts"]:
                    info = self.backup_verified()
                    if data.capture(self.database) != info["snapshot"]:
                        raise data.Stop("Recorded backup does not match frozen production")
                elif target.exists():
                    # Never guess whether a crash left a partial, unverified backup.
                    raise data.Stop(
                        "Unrecorded backup exists; operator review required before resume"
                    )
                else:
                    self.safe()
                    info = data.backup(self.database, target)
                    if data.capture(self.database) != info["snapshot"]:
                        raise data.Stop("Production changed while creating frozen backup")
                    self.artifact("backup", info)
                self.phase("BACKUP_VERIFIED")
            info = self.backup_verified()
            if index < self.phases.index("FROZEN_MANIFEST_VERIFIED"):
                self.safe()
                with data.readonly(self.database) as connection:
                    if data.snapshot(connection) != info["snapshot"]:
                        raise data.Stop("Frozen database differs from verified backup")
                    entries = self.engine.revalidate(
                        connection, self.plan["entries"], self.plan["evidence_paths"]
                    )
                    derived, diagnostic = self.engine.derived_state(
                        connection,
                        entries,
                        self.root / "config/search_profile.yaml",
                        datetime.now(UTC).replace(tzinfo=None).isoformat(" "),
                    )
                self.artifact(
                    "final-manifest",
                    {"entries": entries, "derived": derived, "diagnostic": diagnostic},
                )
                self.phase("FROZEN_MANIFEST_VERIFIED")
            final = self.read_artifact("final-manifest")
            if index < self.phases.index("REHEARSAL_PASSED"):
                # A fresh disposable name avoids treating a crashed rehearsal as proof.
                copy = self.audit / ("rehearsal-" + uuid.uuid4().hex + ".db")
                data.backup(self.audit / "production-backup.db", copy)
                rehearsal = self.engine.correction_engine(
                    copy, final["entries"], final["derived"], info["snapshot"]
                )
                self.artifact("rehearsal", rehearsal)
                self.phase("REHEARSAL_PASSED")
            expected = self.read_artifact("rehearsal")["snapshot"]
            if index < self.phases.index(self.applied_phase):
                self.safe()
                current = data.capture(self.database)
                if (
                    index >= self.phases.index("TRANSACTION_PENDING")
                    and current == expected
                    and expected != info["snapshot"]
                ):
                    self.phase(
                        self.applied_phase, transaction_committed=True, commit_reconciled=True
                    )
                elif current == info["snapshot"]:
                    with data.readonly(self.database) as connection:
                        checked = self.engine.revalidate(
                            connection, final["entries"], self.plan["evidence_paths"]
                        )
                    if checked != final["entries"]:
                        raise data.Stop(
                            "Frozen evidence changed after rehearsal; stop before write"
                        )
                    self.phase("TRANSACTION_PENDING")
                    self.engine.correction_engine(
                        self.database,
                        final["entries"],
                        final["derived"],
                        info["snapshot"],
                        expected,
                        self.fault,
                    )
                    self.phase(self.applied_phase, transaction_committed=True)
                else:
                    raise data.Stop(
                        "Transaction state uncertain; keep maintenance and inspect evidence"
                    )
            if index < self.phases.index("POST_AUDIT_PASSED"):
                self.safe()
                post = data.capture(self.database)
                self.artifact("post-audit", post)
                if post != expected:
                    raise data.Stop("Post-write audit mismatch; do not restart production")
                self.phase("POST_AUDIT_PASSED")
            if index < self.phases.index("EXIT_COMPLETED"):
                if index >= self.phases.index("EXIT_PENDING") and result.get("barrier_active"):
                    if not result.get("quiesced") or data.capture(self.database) != expected:
                        raise data.Stop("Interrupted exit database/quiescence verification failed")
                if index < self.phases.index("EXIT_PENDING"):
                    self.safe()
                    if data.capture(self.database) != expected:
                        raise data.Stop("Database changed after post-audit; no exit")
                    self.artifact("health-baseline", self.health_sample())
                dry, code = self.maintenance.call("exit", session_id=self.state["session_id"])
                self.artifact("exit-dry-run", dry)
                if code != 0:
                    raise data.Stop("Maintenance exit dry-run refused; keep protection")
                self.phase("EXIT_PENDING")
                restored, code = self.maintenance.call(
                    "exit",
                    execute=True,
                    session_id=self.state["session_id"],
                    db_operation_complete=True,
                )
                self.artifact("exit-result", restored)
                if code != 0 or restored.get("operation_status") not in {
                    "RESTORED_HEALTHY",
                    "ALREADY_CLOSED",
                }:
                    raise data.Stop("Exit/restart not verified; resume exact exit journal")
                self.phase("EXIT_COMPLETED")
            if index < self.phases.index("HEALTH_VERIFIED"):
                self.observe_health()
                self.phase("HEALTH_VERIFIED")
            self.phase("COMPLETE")
        except Exception as error:
            phase = self.state["completed_phase"]
            postwrite = self.phases.index(phase) >= self.phases.index("TRANSACTION_PENDING")
            self.state["phase"] = "POST_WRITE_ATTENTION_REQUIRED" if postwrite else "SAFE_STOP"
            self.state["last_stop"] = (
                str(error)
                if isinstance(error, data.Stop)
                else ("Operation failed (" + type(error).__name__ + "); inspect durable evidence")
            )
            self.save()
            raise data.Stop(self.state["last_stop"]) from None

    def health_sample(self):
        with data.readonly(self.database) as connection:
            data.shared_inactive(connection)
            baseline = data.snapshot(connection)
            final = self.read_artifact("final-manifest")
            ids = {
                entry["listing_id"] for entry in final["entries"] if entry["disposition"] == "APPLY"
            }
            current = {
                row["id"]: row for row in data.rows(connection, "listings") if row["id"] in ids
            }
            for entry in final["entries"]:
                if entry["disposition"] == "APPLY" and (
                    current.get(entry["listing_id"], {}).get(entry["field"]) != entry["new"]
                ):
                    raise data.Stop(
                        "A corrected fact was reverted/missing; runtime attention required"
                    )
        logs = {}
        for name in ("property_radar.log", "telegram_control.log", "daily_top_picks.log"):
            path = self.root / "logs" / name
            if path.exists():
                logs[name] = path.stat().st_size
        return {"utc": utc(), "database": baseline, "log_offsets": logs}

    def observe_health(self):
        baseline = self.read_artifact("health-baseline")
        observations = []
        control_identity = None
        for iteration in range(4):
            if iteration:
                self.sleep(self.health_seconds / 3)
            result = self.inspect()
            journal = sessions.SessionStore(self.root).archived(self.state["session_id"])
            if (
                result["barrier_active"]
                or journal["phase"] != "closed"
                or (not sessions.runtime_restored(result, journal))
            ):
                raise data.Stop("Restored runtime/barrier health verification failed")
            control = next(t for t in result["tasks"] if t["name"] == ops.SPECS[1].name)
            if control["state"] == "Running":
                identity = sorted(
                    (w["pid"], w["created"])
                    for w in result["workers"]
                    if w["task"] == control["name"]
                )
                if control_identity is not None and identity != control_identity:
                    raise data.Stop("Telegram Control worker changed during health observation")
                control_identity = identity
            for task in result["tasks"]:
                if task["enabled"] and task["state"] == "Ready" and task["last_result"] != 0:
                    raise data.Stop("Restored task has a failed completed-run result")
            shared_config_inactive(self.root)
            sample = self.health_sample()
            sample["tasks"] = result["tasks"]
            sample["workers"] = result["workers"]
            for table in ("buyer_decisions", "shared_buyer_migration"):
                if (
                    sample["database"]["table_hashes"][table]
                    != baseline["database"]["table_hashes"][table]
                ):
                    raise data.Stop("Unexpected Shared Buyer runtime mutation")
            if sample["log_offsets"].get("daily_top_picks.log") != baseline["log_offsets"].get(
                "daily_top_picks.log"
            ):
                raise data.Stop("Unexpected Daily Top Picks log activity")
            # Bound normal monitoring separately; no assertion that live outbox is frozen.
            if sample["database"]["delivered"] - baseline["database"]["delivered"] > 20:
                raise data.Stop("Notification growth exceeds observation safety ceiling")
            for name, offset in baseline["log_offsets"].items():
                path = self.root / "logs" / name
                if not path.exists() or path.stat().st_size < offset:
                    raise data.Stop("Runtime logs disappeared/rotated; health evidence incomplete")
                with path.open("rb") as stream:
                    stream.seek(offset)
                    text = stream.read(2_000_000).decode("utf-8", errors="replace").lower()
                    if stream.read(1):
                        raise data.Stop("Runtime log observation limit exceeded")
                if any(
                    term in text
                    for term in (
                        "traceback",
                        "database is locked",
                        "maintenance barrier",
                        "telegram_v2",
                        "shared-buyer migration",
                    )
                ):
                    raise data.Stop("Runtime error/forbidden-operation marker observed")
            observations.append(sample)
            self.artifact("health-observations", observations)


def report(
    audit,
    *,
    loader=load_plan,
    phases=PHASES,
    title="Headless remediation operation",
    scope_note=None,
):
    audit = trusted_path(audit)
    _, plan_value, state = loader(audit / "manifest.json")
    summary = {
        "operation_id": state["operation_id"],
        "phase": state["phase"],
        "completed_phase": state["completed_phase"],
        "session_id": state["session_id"],
        "safe_achieved": state["safe_achieved"],
        "backup_recorded": "backup" in state["artifacts"],
        "rehearsal_passed": "rehearsal" in state["artifacts"],
        "transaction_committed": state["transaction_committed"],
        "post_audit_passed": phases.index(state["completed_phase"])
        >= phases.index("POST_AUDIT_PASSED"),
        "exit_completed": phases.index(state["completed_phase"]) >= phases.index("EXIT_COMPLETED"),
        "last_stop": state["last_stop"],
    }
    lines = [
        "# " + title,
        "",
        "```json",
        json.dumps(summary, indent=2),
        "```",
        "",
        "## Reviewed candidates",
        "",
        "| ID | Field | Expected old | Proposed | Disposition |",
        "| ---: | --- | --- | --- | --- |",
    ]
    entries = plan_value["entries"]
    if "final-manifest" in state["artifacts"]:
        final = unseal(audit / "final-manifest.json")
        if data.digest(final) != state["artifacts"]["final-manifest"]:
            raise data.Stop("Final manifest hash mismatch")
        entries = final["entries"]
    for entry in entries:
        lines.append(
            f"| {entry['listing_id']} | {entry['field']} | {entry['expected_old']} "
            f"| {entry['new']} | {entry['disposition']} |"
        )

    def block(title, value):
        lines.extend(["", "## " + title, "", "```json", json.dumps(value, indent=2), "```"])

    block(
        "Plan baseline",
        {
            key: plan_value["baseline"][key]
            for key in (
                "integrity",
                "fk",
                "counts",
                "source_counts",
                "events",
                "outbox_status",
                "delivered",
                "identity_hash",
            )
        },
    )
    block(
        "Revisions and manifest integrity",
        {
            "production_revision": plan_value["production_revision"],
            "tool": plan_value["tool"],
            "manifest_sha256": state["manifest_sha256"],
            "generated_at": plan_value["generated_at"],
        },
    )

    def artifact(name):
        value = unseal(audit / (name + ".json"))
        if data.digest(value) != state["artifacts"][name]:
            raise data.Stop("Report artifact binding mismatch")
        return value

    if "backup" in state["artifacts"]:
        info = artifact("backup")
        block(
            "Verified frozen backup",
            {
                "path": info["path"],
                "sha256": info["sha256"],
                "baseline": {
                    key: info["snapshot"][key]
                    for key in (
                        "integrity",
                        "fk",
                        "counts",
                        "source_counts",
                        "events",
                        "outbox_status",
                        "delivered",
                        "identity_hash",
                        "table_hashes",
                    )
                },
            },
        )
    if "rehearsal" in state["artifacts"]:
        proof = artifact("rehearsal")
        block(
            "Rehearsed exact row and table changes",
            {
                "listing_diff": proof["listing_diff"],
                "other_table_changes": proof["other_table_changes"],
                "expected_database_sha256": data.digest(proof["snapshot"]),
            },
        )
    if "post-audit" in state["artifacts"]:
        post = artifact("post-audit")
        proof = artifact("rehearsal")["snapshot"]
        block(
            "Post-write audit",
            {
                "matches_rehearsal": post == proof,
                "integrity": post["integrity"],
                "fk": post["fk"],
                "counts": post["counts"],
                "source_counts": post["source_counts"],
                "events": post["events"],
                "outbox_status": post["outbox_status"],
                "delivered": post["delivered"],
                "identity_hash": post["identity_hash"],
            },
        )
    if "final-manifest" in state["artifacts"]:
        block("Affected-record score diagnostics", artifact("final-manifest")["diagnostic"])
    if "latest-maintenance" in state["artifacts"]:
        machine = artifact("latest-maintenance")
        block(
            "Latest observed maintenance state",
            {
                key: machine.get(key)
                for key in (
                    "overall_status",
                    "maintenance_status",
                    "safe_for_db_maintenance",
                    "barrier_active",
                    "restart_blocked",
                    "tasks",
                    "ambiguous_processes",
                    "duplicates",
                    "stale_processes",
                )
            },
        )
    if "exit-result" in state["artifacts"]:
        exit_result = artifact("exit-result")
        block(
            "Exit policy restoration",
            {
                key: exit_result.get(key)
                for key in ("operation_status", "barrier_active", "task_policy_snapshot", "tasks")
            },
        )
    if "health-observations" in state["artifacts"]:
        health = artifact("health-observations")
        block(
            "Post-restart observations",
            [
                {
                    "utc": item["utc"],
                    "tasks": item["tasks"],
                    "events": item["database"]["events"],
                    "delivered": item["database"]["delivered"],
                }
                for item in health
            ],
        )
    lines += [
        "",
        scope_note
        or (
            "Street/location: zero corrections. No identity migration, enrichment, "
            "delivery, Shared Buyer activation or Daily Top Picks enablement is authorized."
        ),
        "",
        "Immutable plan receipt and checksummed state/artifacts protect against accidental edits, "
        "not malicious local administrator access. Inspect backup, rehearsal, post-audit, "
        "maintenance and health JSON evidence alongside this report.",
        "",
        "If stopped with a barrier: DO NOT restart production manually or remove the barrier. "
        "Use resume --execute for this manifest from standalone Command Prompt. "
        "Unknown sessions, unrecorded backups or unexplained DB changes require operator review. "
        "No whole-file restore is automatic.",
        "",
    ]
    temporary = audit / ("report.md." + uuid.uuid4().hex + ".tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        stream.write("\n".join(lines))
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, audit / "report.md")
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("plan", "execute", "resume", "status", "report"))
    parser.add_argument("--production-root", type=Path, default=TOOL_ROOT)
    parser.add_argument("--database", type=Path)
    parser.add_argument("--audit-dir", type=Path)
    parser.add_argument("--olx-evidence", type=Path, action="append", default=[])
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args(argv)
    try:
        root = trusted_path(args.production_root)
        if args.command == "plan":
            if args.execute or not args.database or not args.audit_dir:
                parser.error("plan requires --database and --audit-dir; never --execute")
            target = plan(root, args.database, args.audit_dir, args.olx_evidence)
            print(f"Audit: {target.parent}\nPhase: PREFLIGHT\nManifest: {target}")
        else:
            if not args.manifest:
                parser.error("--manifest is required")
            audit, value, state = load_plan(args.manifest)
            if root != Path(value["production_root"]):
                raise data.Stop("CLI production root differs from plan")
            if args.command == "report":
                if args.execute:
                    parser.error("report is non-mutating")
                print(json.dumps(report(audit), indent=2))
            elif args.command == "status":
                if args.execute:
                    parser.error("status is read-only")
                real, _ = Maintenance(root).call("status")
                database = trusted_path(value["database"])
                backup_path = trusted_path(audit / "production-backup.db")
                backup_info = (
                    unseal(audit / "backup.json") if "backup" in state["artifacts"] else None
                )
                backup_match = bool(
                    backup_info
                    and backup_path.is_file()
                    and data.file_hash(backup_path) == backup_info["sha256"]
                )
                print(
                    json.dumps(
                        {
                            "audit": str(audit),
                            "runner_state": state,
                            "machine_maintenance": real,
                            "backup_exists": (audit / "production-backup.db").is_file(),
                            "backup_hash_matches": backup_match,
                            "current_database_fingerprint": data.digest(data.capture(database)),
                        },
                        indent=2,
                    )
                )
            else:
                if TOOL_ROOT != root or sys.platform != "win32":
                    raise data.Stop("Execution must use the deployed production tool on Windows")
                runner = Runner(args.manifest, Maintenance(root))
                if args.execute:
                    # Same control mutex; Win32 mutex recursion is owned by this thread.
                    # Serializes different runner instances and existing maintenance operators.
                    with sessions.windows_gate(root, control=True):
                        runner = Runner(args.manifest, Maintenance(root))
                        runner.run(execute=True, resume=args.command == "resume")
                else:
                    runner.run()
        return 0
    except Exception as error:
        message = (
            str(error)
            if isinstance(error, data.Stop)
            else ("Inspection/operation failed (" + type(error).__name__ + "); no unsafe fallback")
        )
        print(message, file=sys.stderr)
        if args.manifest:
            print(
                f"Audit: {args.manifest.parent}\n"
                "Inspect state.json/report.md. If a session exists, keep its protection; "
                "resume only through the documented workflow.",
                file=sys.stderr,
            )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
