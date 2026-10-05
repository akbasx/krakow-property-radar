"""Durable, fail-closed Windows maintenance sessions. No application/.env imports."""

import ctypes
import json
import os
import subprocess
import time
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

try:  # Both direct script and package imports, without importing application code.
    from . import maintenance as ops
except ImportError:
    import maintenance as ops

VERSION = 1
LAUNCHER_HASHES = {
    "run_property_radar.ps1": "c6e2b2b5d50a895bb441d03321dffdad8a2d0193409d2cd0ff7fedfdba29a802",
    "run_telegram_control.ps1": "84a902a7ab198da7c12fa2673ec8c6c5c12251c3659045a369c88c9b5f504834",
    "run_daily_top_picks.ps1": "1e7fe93eddd59a31bc93126c9fe840ee437dc68abc7720ab3d08a348a280ffb7",
    "maintenance_gate.ps1": "eb6cbc0103a69620766d14384984dba0b1e084095e71aa400d091195461fda12",
}
PHASES = {"entering", "active", "restoring", "released", "closed"}
STALE_AFTER = timedelta(hours=24)
FAILURES = (OSError, RuntimeError, ValueError, KeyError, TypeError, subprocess.SubprocessError)


class Refused(RuntimeError):
    """Only fixed, non-secret local diagnostics may be shown to the operator."""


def now():
    return datetime.now(UTC).isoformat()


@contextmanager
def windows_gate(root, control=False):
    """Same global mutex as launchers; abandoned owners never remove the barrier."""
    if os.name != "nt":
        raise RuntimeError("Windows maintenance gates are required")
    name = "Global\\KrakowPropertyRadarMaintenance_" + ops.fingerprint(ops.canonical(str(root)))
    if control:
        name += "_Control"
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
    kernel.CreateMutexW.restype = ctypes.c_void_p
    kernel.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    kernel.ReleaseMutex.argtypes = [ctypes.c_void_p]
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel.CreateMutexW(None, False, name)
    if not handle:
        raise RuntimeError("Cannot open maintenance gate")
    acquired = False
    try:
        acquired = kernel.WaitForSingleObject(handle, 30000) in {0, 0x80}
        if not acquired:
            raise RuntimeError("Maintenance gate unavailable")
        yield
    finally:
        if acquired:
            kernel.ReleaseMutex(handle)
        kernel.CloseHandle(handle)


def atomic_json(path, value):
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        with temporary.open("x", encoding="utf-8") as stream:
            json.dump(value, stream, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def plain_path(path):
    """Reject symlinks/junctions along existing path components, including files."""
    for part in (path, *path.parents):
        if part.is_symlink() or part.is_junction():
            return False
    return True


def read_json(path):
    def unique_keys(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                raise ValueError("Duplicate metadata key")
            value[key] = item
        return value

    contents = path.read_text(encoding="utf-8")
    if len(contents) > 65536:
        raise ValueError("Oversized metadata")
    return json.loads(contents, object_pairs_hook=unique_keys)


class SessionStore:
    def __init__(self, root):
        self.root = Path(root)
        self.directory = self.root / ".maintenance"
        self.active = self.directory / "active"
        self.archives = self.directory / "archive"
        self.database = self.root / "data/property_radar.db"

    def validate(self, value):
        if (
            not isinstance(value, dict)
            or type(value.get("version")) is not int
            or value["version"] != VERSION
        ):
            raise ValueError("Unsupported session")
        allowed = {
            "version",
            "tool",
            "session_id",
            "created_at",
            "validated_at",
            "production_root",
            "database_path",
            "database_fingerprint",
            "phase",
            "db_operation_complete",
            "task_policy_snapshot",
            "release_last_runs",
            "started_tasks",
            "closed_at",
        }
        if set(value) - allowed or value.get("tool") != "maintenance-barrier-v2":
            raise ValueError("Unexpected metadata fields/tool")
        if (
            not isinstance(value.get("session_id"), str)
            or str(uuid.UUID(value["session_id"])) != value["session_id"]
        ):
            raise ValueError("Invalid session ID")
        if value["phase"] not in PHASES:
            raise ValueError("Invalid phase")
        if ops.canonical(value["production_root"]) != ops.canonical(str(self.root)):
            raise ValueError("Wrong root")
        if value["database_fingerprint"] != ops.fingerprint(str(self.database.resolve())):
            raise ValueError("Wrong database")
        if value["database_path"] != str(self.database.resolve()):
            raise ValueError("Wrong database path")
        for field in ("created_at", "validated_at"):
            stamp = datetime.fromisoformat(value[field])
            if stamp.tzinfo is None or stamp > datetime.now(UTC) + timedelta(minutes=5):
                raise ValueError("Invalid timestamp")
        policies = value["task_policy_snapshot"]
        if not isinstance(policies, dict) or set(policies) != {s.name for s in ops.SPECS}:
            raise ValueError("Incomplete policy")
        for policy in policies.values():
            if not isinstance(policy, dict) or set(policy) != {
                "enabled",
                "state",
                "last_run",
                "definition_fingerprint",
            }:
                raise ValueError("Invalid policy structure")
            if type(policy["enabled"]) is not bool or policy["state"] not in {
                "Ready",
                "Disabled",
                "Running",
                "Queued",
            }:
                raise ValueError("Invalid policy")
            if not isinstance(policy["definition_fingerprint"], str):
                raise ValueError("Invalid task identity")
        if type(value["db_operation_complete"]) is not bool:
            raise ValueError("Invalid completion declaration")
        if value["db_operation_complete"] != (
            value["phase"] in {"restoring", "released", "closed"}
        ):
            raise ValueError("Inconsistent completion/phase")
        if "started_tasks" in value and (
            not isinstance(value["started_tasks"], list)
            or any(
                task not in {s.name for s in ops.SPECS if s.enabled}
                for task in value["started_tasks"]
            )
        ):
            raise ValueError("Invalid restart journal")
        if "release_last_runs" in value and (
            not isinstance(value["release_last_runs"], dict)
            or set(value["release_last_runs"]) != set(policies)
        ):
            raise ValueError("Incomplete release journal")
        if policies[ops.SPECS[-1].name]["enabled"]:
            raise ValueError("Daily Top Picks must retain disabled policy")
        return value

    def read(self):
        """Never create files. Corruption remains a visible barrier, not expiry."""
        if not plain_path(self.directory) or not plain_path(self.active):
            return None, True, "Maintenance state uses a redirected path"
        try:
            self.active.stat()
        except FileNotFoundError:
            return None, False, None
        except OSError:
            return None, True, "Maintenance barrier visibility failed"
        try:
            path = self.active / "session.json"
            if not plain_path(path):
                raise ValueError("Redirected metadata")
            value = self.validate(read_json(path))
            if value["phase"] in {"released", "closed"}:
                raise ValueError("Invalid active phase")
            return value, True, None
        except FAILURES:
            return None, True, "Maintenance metadata missing, corrupt, or mismatched; keep blocked"

    def publish(self, value):
        self.directory.mkdir(exist_ok=True)
        staging = self.directory / ("prepared-" + value["session_id"])
        staging.mkdir()
        atomic_json(staging / "session.json", value)
        # Full snapshot becomes visible atomically BEFORE any task/runtime change.
        staging.rename(self.active)

    def save(self, value, archived=False):
        path = self.archives / value["session_id"] if archived else self.active
        atomic_json(path / "session.json", value)

    def release(self, value):
        value["phase"] = "restoring"
        self.save(value)
        self.archives.mkdir(exist_ok=True)
        # Atomic rename is the release point; the archive itself is the recovery journal.
        self.active.rename(self.archives / value["session_id"])
        value["phase"] = "released"
        self.save(value, archived=True)

    def archived(self, session_id):
        if not session_id or str(uuid.UUID(session_id)) != session_id:
            raise ValueError("Specify a valid session ID")
        path = self.archives / session_id / "session.json"
        if not plain_path(path):
            raise ValueError("Redirected archive")
        value = self.validate(read_json(path))
        if value["phase"] not in {"restoring", "released", "closed"}:
            raise ValueError("Archive is not an exit journal")
        return value

    def pending(self):
        if not plain_path(self.archives):
            return [], "Archive path redirected; manual inspection required"
        if not self.archives.exists():
            return [], None
        journals = []
        try:
            for path in self.archives.iterdir():
                value = self.archived(path.name)
                if value["phase"] != "closed":
                    journals.append(
                        {
                            k: value[k]
                            for k in ("session_id", "phase", "created_at", "db_operation_complete")
                        }
                    )
        except FAILURES:
            return journals, "Archive metadata unreadable/corrupt; manual inspection required"
        return journals, None


def definition_fingerprint(task):
    return ops.fingerprint(json.dumps(task.get("actions", []), sort_keys=True))


def installation_blockers(store):
    blockers = []
    root = store.root
    if not root.is_absolute() or not root.is_dir() or not plain_path(root):
        blockers.append("Production root missing, relative, or redirected")
    for name, expected_hash in LAUNCHER_HASHES.items():
        path = root / "scripts" / name
        try:
            if (
                not plain_path(path)
                or ops.fingerprint(path.read_text(encoding="utf-8-sig")) != expected_hash
            ):
                blockers.append(f"Launcher barrier installation unverified: {name}")
        except OSError:
            blockers.append(f"Launcher barrier installation unreadable: {name}")
    if not plain_path(store.directory) or not plain_path(store.database):
        blockers.append("Maintenance/database path is redirected")
    if not (root / ".venv/Scripts/python.exe").is_file():
        blockers.append("Production interpreter missing")
    return blockers


def inspect(backend, store, stale_roots=(), base_executables=(), database_probe=None):
    snapshot = backend.snapshot()
    database = database_probe() if database_probe else ops.probe_database(store.database)
    result = ops.report(snapshot, str(store.root), stale_roots, base_executables, database)
    session, barrier, error = store.read()
    pending, archive_error = store.pending()
    installation_errors = installation_blockers(store)
    blockers = list(installation_errors)
    if error:
        blockers.append(error)
    if archive_error:
        blockers.append(archive_error)
    if pending:
        blockers.append("Interrupted exit journal remains; resume exit with its session ID")
    if session is None:
        blockers.append("No valid active maintenance session")
    else:
        if session["phase"] != "active":
            blockers.append("Maintenance enter/restore is incomplete")
        for task in snapshot["tasks"]:
            policy = session["task_policy_snapshot"].get(task["name"])
            if policy and policy["definition_fingerprint"] != definition_fingerprint(task):
                blockers.append(f"Task definition changed during session: {task['name']}")
    stale = bool(
        session
        and datetime.now(UTC) - datetime.fromisoformat(session["validated_at"]) > STALE_AFTER
    )
    if stale:
        blockers.append("Stale session requires explicit recovery acknowledgement")
    if not barrier:
        blockers.append("Durable restart barrier absent")
    task_blocked = all(
        t["enabled"] is False
        and t["definition_ok"]
        and not t.get("error")
        and t["state"] == "Disabled"
        for t in result["tasks"]
    )
    if not task_blocked:
        blockers.append("All intended tasks must be disabled and stopped with verified actions")
    if not result["quiesced"]:
        blockers.append("Writer quiescence/visibility not established")
    if snapshot.get("extra_tasks"):
        blockers.append("Additional project task restart paths require manual review")
    if not database or not database.get("readable"):
        blockers.append("Read-only database structural readability unproven")
    safe = not blockers
    result.update(
        maintenance_session=session,
        pending_exit_journals=pending,
        inspection_errors=snapshot.get("errors", []),
        unknown_restart_tasks=snapshot.get("extra_tasks", []),
        installation_verified=not installation_errors,
        barrier_active=barrier,
        restart_blocked=barrier
        and task_blocked
        and not installation_errors
        and not snapshot.get("extra_tasks"),
        task_policy_snapshot=session["task_policy_snapshot"] if session else None,
        task_states=result["tasks"],
        worker_trees=result["workers"],
        stale_workers=result["stale_processes"],
        safe_for_db_maintenance=safe,
        safe_for_maintenance=safe,
        maintenance_status="SAFE FOR DB MAINTENANCE" if safe else "NOT SAFE FOR DB MAINTENANCE",
        maintenance_blockers=blockers,
        recovery_required=bool(
            archive_error
            or pending
            or (barrier and (error or stale or not session or session["phase"] != "active"))
        ),
        stale_session=stale,
        safety_scope="Controlled Property Radar launchers/tasks only; external SQLite exclusivity "
        "is not reserved; WAL-aware backup/operation-specific locking required",
    )
    if barrier:
        result["overall_status"] = "MAINTENANCE_READY" if safe else "MAINTENANCE_BLOCKED"
    elif pending or archive_error:
        result["overall_status"] = "RECOVERY_REQUIRED"
    return result, snapshot


def policy_ok(snapshot, store, session=None):
    if snapshot.get("errors") or snapshot.get("extra_tasks") or installation_blockers(store):
        return False
    for spec in ops.SPECS:
        matches = [t for t in snapshot["tasks"] if t["name"] == spec.name]
        if len(matches) != 1:
            return False
        task = matches[0]
        if (
            task.get("error")
            or type(task.get("enabled")) is not bool
            or task.get("state") not in {"Ready", "Disabled", "Running", "Queued"}
            or not ops.task_definition_ok(task, spec, str(store.root))
        ):
            return False
        if (
            session
            and definition_fingerprint(task)
            != session["task_policy_snapshot"][spec.name]["definition_fingerprint"]
        ):
            return False
    return True


def runtime_restored(result, session, started=()):
    started = set(started) | set(session.get("started_tasks", []))
    if (
        result["stale_processes"]
        or result["duplicates"]
        or result["ambiguous_processes"]
        or result["inspection_errors"]
        or result["unknown_restart_tasks"]
        or not result["installation_verified"]
    ):
        return False
    for task in result["tasks"]:
        policy = session["task_policy_snapshot"][task["name"]]
        if task["enabled"] != policy["enabled"] or not task["definition_ok"] or task.get("error"):
            return False
        if not policy["enabled"]:
            if task["state"] != "Disabled" or task["worker_trees"]:
                return False
        elif policy["state"] in {"Running", "Queued"} and task["name"] != ops.SPECS[2].name:
            if task["state"] == "Running":
                workers = [w for w in result["workers"] if w["task"] == task["name"]]
                if (
                    len(task["worker_trees"]) != 1
                    or not any(w["kind"] == "python" for w in workers)
                    or not any(w["kind"] == "launcher" for w in workers)
                ):
                    return False
            elif not (
                task["name"] == ops.SPECS[0].name
                and task["last_result"] == 0
                and task.get("last_run")
                != session.get("release_last_runs", {}).get(task["name"], policy.get("last_run"))
                and task["name"] in started
                and not task["worker_trees"]
            ):
                return False
        elif task["state"] not in {"Ready", "Running"}:
            return False
    return True


def run_session(
    backend,
    command,
    root,
    *,
    execute=False,
    session_id=None,
    db_operation_complete=False,
    acknowledge_stale=False,
    terminate_survivors=False,
    timeout=15,
    poll=1,
    stale_roots=(),
    base_executables=(),
    database_probe=None,
    gate=windows_gate,
    sleep=time.sleep,
    monotonic=time.monotonic,
):
    store = SessionStore(root)

    def observe():
        return inspect(backend, store, stale_roots, base_executables, database_probe)

    result, snapshot = observe()
    session = result["maintenance_session"]
    actions = []
    result.update(
        command=command,
        dry_run=not execute and command in {"enter", "exit", "recover"},
        actions=actions,
    )
    if command in {"status", "verify"} or (command == "recover" and not execute):
        if command == "recover":
            result["recovery_advice"] = (
                "Keep barrier; use recover --execute --session-id ID to finish enter. "
                "Use exit --db-operation-complete --session-id ID only after DB work is complete. "
                "Corrupt/missing metadata needs manual reconstruction from a trusted "
                "policy snapshot."
            )
        return result, 0 if result["safe_for_db_maintenance"] else 2
    if command == "recover":
        command = "enter"
    if command == "enter":
        actions.append(
            {
                "operation": "reuse_active_barrier"
                if result["barrier_active"]
                else "publish_session_barrier",
                "path": str(store.active),
            }
        )
        actions.extend(
            {"operation": "disable_task", "task": t["name"]}
            for t in snapshot["tasks"]
            if t.get("enabled") is True
        )
        actions.extend(
            {"operation": "stop_task", "task": t["name"]}
            for t in snapshot["tasks"]
            if t["state"] in {"Running", "Queued"}
            or any(w["task"] == t["name"] for w in result["workers"])
        )
        actions.extend(
            {
                "operation": "terminate_if_authorized_survivor",
                "pid": w["pid"],
                "authorized": terminate_survivors,
            }
            for w in result["workers"]
            if w["terminable"]
        )
        if not session and not result["barrier_active"]:
            result["task_policy_snapshot"] = {
                t["name"]: {k: t.get(k) for k in ("enabled", "state", "last_run")}
                for t in snapshot["tasks"]
            }
    else:
        if not session and not result["barrier_active"]:
            try:
                session = store.archived(session_id)
            except FAILURES:
                result["operation_status"] = "REFUSED_NO_VALID_EXIT_JOURNAL"
                return result, 1
        if session:
            result["maintenance_session"] = session
            result["task_policy_snapshot"] = session["task_policy_snapshot"]
            actions.extend(
                {"operation": "restore_enabled_policy", "task": name, "enabled": p["enabled"]}
                for name, p in session["task_policy_snapshot"].items()
            )
            actions.append({"operation": "archive_and_release_barrier", "path": str(store.active)})
            actions.extend(
                {"operation": "start_previously_running_task", "task": s.name}
                for s in ops.SPECS
                if s.enabled
                and session["task_policy_snapshot"][s.name]["enabled"]
                and session["task_policy_snapshot"][s.name]["state"] in {"Running", "Queued"}
            )
    if not execute:
        result["operation_status"] = "DRY_RUN"
        result["requires_db_operation_complete"] = command == "exit"
        return result, 0 if policy_ok(snapshot, store, session) and (
            session is not None or not result["barrier_active"]
        ) and (command != "enter" or session or not result["recovery_required"]) else 1

    try:
        with gate(store.root, control=True):
            # Re-read after serialized mutation ownership; dry-run never acquires locks.
            result, snapshot = observe()
            active_session = result["maintenance_session"]
            if result["barrier_active"]:
                session = active_session
                if not session or session["session_id"] != session_id:
                    raise Refused("Active session ID/metadata must be verified")
                if result["stale_session"] and not acknowledge_stale:
                    raise Refused("Stale session needs explicit acknowledgement")
            elif command == "exit":
                session = store.archived(session_id)
            else:
                session = None
            if not policy_ok(snapshot, store, session):
                raise Refused("Task definitions, visibility, or installation invalid")
            if command == "enter":
                if session and session["phase"] == "restoring":
                    raise Refused("Interrupted restore must resume exit")
                if not session:
                    if result["recovery_required"]:
                        raise Refused("Unresolved exit/archive journal requires recovery first")
                    # Never activate Daily Top Picks after an abnormal preflight policy.
                    if next(t for t in snapshot["tasks"] if t["name"] == ops.SPECS[-1].name)[
                        "enabled"
                    ]:
                        raise Refused("Daily Top Picks policy unexpectedly enabled")
                    session = dict(
                        version=VERSION,
                        tool="maintenance-barrier-v2",
                        session_id=str(uuid.uuid4()),
                        created_at=now(),
                        validated_at=now(),
                        production_root=str(store.root),
                        database_path=str(store.database.resolve()),
                        database_fingerprint=ops.fingerprint(str(store.database.resolve())),
                        phase="entering",
                        db_operation_complete=False,
                        task_policy_snapshot={
                            t["name"]: dict(
                                enabled=t["enabled"],
                                state=t["state"],
                                last_run=t.get("last_run"),
                                definition_fingerprint=definition_fingerprint(t),
                            )
                            for t in snapshot["tasks"]
                        },
                    )
                    with gate(store.root):
                        store.publish(session)
                elif result["safe_for_db_maintenance"]:
                    result.update(
                        operation_status="ALREADY_ACTIVE",
                        command=command,
                        dry_run=False,
                        actions=actions,
                    )
                    return result, 0
                original = {
                    (w["pid"], w["created"]): w for w in result["workers"] if w["terminable"]
                }
                for task in snapshot["tasks"]:
                    if task["enabled"]:
                        backend.set_task_enabled(task["name"], False)
                # Revalidate actions immediately before stopping any tasks.
                fresh_result, fresh = observe()
                if not policy_ok(fresh, store, session):
                    raise Refused("Task definitions changed before stop")
                for task in fresh["tasks"]:
                    if task["state"] in {"Running", "Queued"} or any(
                        w["task"] == task["name"] for w in fresh_result["workers"]
                    ):
                        backend.stop_task(task["name"])
                deadline = monotonic() + timeout
                while True:
                    result, _ = observe()
                    if result["quiesced"] or monotonic() >= deadline:
                        break
                    sleep(poll)
                if terminate_survivors:
                    for worker in sorted(result["workers"], key=lambda w: w["depth"], reverse=True):
                        identity = original.get((worker["pid"], worker["created"]))
                        task = next(t for t in result["tasks"] if t["name"] == worker["task"])
                        if (
                            identity
                            and worker["terminable"]
                            and task["enabled"] is False
                            and task["state"] == "Disabled"
                            and identity["command_fingerprint"] == worker["command_fingerprint"]
                            and identity["executable"] == worker["executable"]
                        ):
                            backend.terminate(worker)
                session.update(phase="active", validated_at=now())
                store.save(session)
                deadline = monotonic() + timeout
                while True:
                    result, _ = observe()
                    if result["safe_for_db_maintenance"] or monotonic() >= deadline:
                        break
                    sleep(poll)
                result["operation_status"] = (
                    "ACTIVE_SAFE" if result["safe_for_db_maintenance"] else "ACTIVE_BLOCKED"
                )
                code = 0 if result["safe_for_db_maintenance"] else 1
            else:
                if not db_operation_complete:
                    raise Refused("Explicit DB-operation-complete declaration required")
                if (
                    datetime.now(UTC) - datetime.fromisoformat(session["validated_at"])
                    > STALE_AFTER
                    and not acknowledge_stale
                    and session["phase"] != "closed"
                ):
                    raise Refused("Stale exit journal requires explicit acknowledgement")
                if result["barrier_active"]:
                    if not result["quiesced"]:
                        raise Refused("Writers/uncertainty remain; keep barrier")
                    if not result["database"].get("readable"):
                        raise Refused(
                            "Database structural readability required before exit release"
                        )
                    session.update(
                        phase="restoring", db_operation_complete=True, validated_at=now()
                    )
                    store.save(session)
                    for name, policy in session["task_policy_snapshot"].items():
                        current = next(t for t in backend.snapshot()["tasks"] if t["name"] == name)
                        if not policy_ok(backend.snapshot(), store, session):
                            raise Refused("Task definition changed during restore")
                        if current["enabled"] != policy["enabled"]:
                            backend.set_task_enabled(name, policy["enabled"])
                    # Enabling tasks under the barrier may spawn launchers which refuse to run.
                    # Wait for them to leave, then recheck under the shared startup gate.
                    deadline = monotonic() + timeout
                    while True:
                        result, snapshot = observe()
                        if result["quiesced"] or monotonic() >= deadline:
                            break
                        sleep(poll)
                    with gate(store.root):
                        result, snapshot = observe()
                        if not result["quiesced"] or not policy_ok(snapshot, store, session):
                            raise Refused("Restore release not quiescent/verified")
                        if any(
                            t["enabled"] != session["task_policy_snapshot"][t["name"]]["enabled"]
                            for t in snapshot["tasks"]
                        ):
                            raise Refused("Original task policy not restored exactly")
                        session["release_last_runs"] = {
                            t["name"]: t.get("last_run") for t in snapshot["tasks"]
                        }
                        store.release(session)
                elif not session["db_operation_complete"]:
                    raise Refused("Archive does not record completion; manual review required")
                elif session["phase"] == "closed":
                    if not runtime_restored(result, session):
                        raise Refused("Closed session runtime no longer healthy; inspect manually")
                    result.update(
                        maintenance_session=session,
                        operation_status="ALREADY_CLOSED",
                        task_policy_snapshot=session["task_policy_snapshot"],
                        command=command,
                        dry_run=False,
                        actions=actions,
                    )
                    return result, 0
                started = set()
                for spec in ops.SPECS:
                    policy = session["task_policy_snapshot"][spec.name]
                    result, snapshot = observe()
                    if not policy_ok(snapshot, store, session):
                        raise Refused("Task identity changed before restart")
                    task = next(t for t in result["tasks"] if t["name"] == spec.name)
                    if (
                        result["stale_processes"]
                        or result["duplicates"]
                        or result["ambiguous_processes"]
                    ):
                        raise Refused("Runtime ambiguous; refusing restart")
                    baseline = session.get("release_last_runs", {}).get(
                        spec.name, policy.get("last_run")
                    )
                    if (
                        spec.periodic
                        and task["state"] == "Ready"
                        and task["last_result"] == 0
                        and task.get("last_run") != baseline
                        and not task["worker_trees"]
                    ):
                        started.add(spec.name)
                        # A fresh post-release scheduled/previously requested run finished.
                        continue
                    if (
                        spec.enabled
                        and policy["enabled"]
                        and policy["state"] in {"Running", "Queued"}
                        and task["state"] != "Running"
                        and not task["worker_trees"]
                    ):
                        session.setdefault("started_tasks", []).append(spec.name)
                        store.save(session, archived=True)
                        backend.start_task(spec.name)
                        started.add(spec.name)
                deadline = monotonic() + timeout
                while True:
                    result, _ = observe()
                    if runtime_restored(result, session, started) or monotonic() >= deadline:
                        break
                    sleep(poll)
                restored = runtime_restored(result, session, started)
                if restored:
                    session.update(phase="closed", closed_at=now())
                    store.save(session, archived=True)
                    result, _ = observe()
                    result["overall_status"] = "RESTORED_HEALTHY"
                result.update(
                    maintenance_session=session,
                    task_policy_snapshot=session["task_policy_snapshot"],
                    recovery_required=not restored,
                    operation_status="RESTORED_HEALTHY" if restored else "RESTORE_NOT_VERIFIED",
                )
                code = 0 if restored else 1
    except FAILURES as error:
        result, _ = observe()
        result.update(
            operation_status="REFUSED_OR_INTERRUPTED",
            overall_status="OPERATION_REFUSED",
            recovery_required=True,
            safe_for_maintenance=False,
            safe_for_db_maintenance=False,
            maintenance_status="NOT SAFE FOR DB MAINTENANCE",
        )
        result["maintenance_blockers"].append(
            str(error)
            if isinstance(error, Refused)
            else "Operation/inspection failed; inspect session and policy; "
            "no automatic barrier removal"
        )
        code = 1
    result.update(command=command, dry_run=False, actions=actions)
    return result, code
