"""Only synthetic tasks/processes and temporary roots; no production mutations."""

import copy
import json
import ntpath
import os
import shutil
import sqlite3
import subprocess
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from scripts import maintenance as ops
from scripts import maintenance_session as sessions


class Crash(BaseException):
    pass


class Backend:
    def __init__(self, root, enabled=(True, True, False), running=True):
        self.root = str(root)
        self.value = {"tasks": [], "processes": []}
        self.mutations = []
        self.crash_after = None
        self.fail_restore = None
        self.keep_children = True
        self.duplicate_start = False
        for index, spec in enumerate(ops.SPECS):
            self.value["tasks"].append(
                dict(
                    name=spec.name,
                    enabled=enabled[index],
                    state="Running"
                    if enabled[index] and running
                    else ("Ready" if enabled[index] else "Disabled"),
                    last_run="before",
                    last_result=0,
                    error=None,
                    actions=[
                        dict(
                            executable="powershell.exe",
                            working_directory=self.root,
                            arguments=f'-NoProfile -File "{root / "scripts" / spec.launcher}"',
                        )
                    ],
                )
            )
            if enabled[index] and running:
                self.value["processes"] += [
                    self.process(10 + index * 10, index, launcher=True),
                    self.process(11 + index * 10, index, parent=10 + index * 10),
                ]

    def process(self, pid, spec=0, parent=0, launcher=False, root=None):
        root = root or self.root
        definition = ops.SPECS[spec]
        exe = ntpath.join(root, ".venv", "Scripts", "python.exe")
        command = f'"{exe}" -m {definition.module}'
        if launcher:
            exe = r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
            command = (
                f'"{exe}" -NoProfile -File "{ntpath.join(root, "scripts", definition.launcher)}"'
            )
        return dict(
            pid=pid,
            parent_pid=parent,
            created=str(pid * 10),
            executable=exe,
            command_line=command,
            name=ntpath.basename(exe),
        )

    def snapshot(self):
        return copy.deepcopy(self.value)

    def changed(self, operation, name):
        self.mutations.append((operation, name))
        if self.crash_after == operation:
            raise Crash()

    def task(self, name):
        return next(t for t in self.value["tasks"] if t["name"] == name)

    def set_task_enabled(self, name, enabled):
        if enabled and self.fail_restore == name:
            raise RuntimeError("Fake denied restore")
        task = self.task(name)
        task["enabled"] = enabled
        if task["state"] != "Running":
            task["state"] = "Ready" if enabled else "Disabled"
        self.changed("enable" if enabled else "disable", name)

    def stop_task(self, name):
        task = self.task(name)
        task["state"] = "Ready" if task["enabled"] else "Disabled"
        spec = next(s for s in ops.SPECS if s.name == name)
        self.value["processes"] = [
            p
            for p in self.value["processes"]
            if not (
                spec.launcher in p["command_line"]
                or (not self.keep_children and spec.module in p["command_line"])
            )
        ]
        self.changed("stop", name)

    def terminate(self, worker):
        current = next((p for p in self.value["processes"] if p["pid"] == worker["pid"]), None)
        if current and (
            current["created"] != worker["created"]
            or ops.fingerprint(current["command_line"]) != worker["command_fingerprint"]
        ):
            raise RuntimeError("Fake PID reused")
        self.value["processes"] = [p for p in self.value["processes"] if p["pid"] != worker["pid"]]
        self.changed("terminate", worker["pid"])

    def start_task(self, name):
        assert self.task(name)["enabled"]
        assert name != ops.SPECS[2].name
        assert not (Path(self.root) / ".maintenance/active").exists()
        spec = next(i for i, s in enumerate(ops.SPECS) if s.name == name)
        self.task(name).update(state="Running", last_run="after")
        self.value["processes"] += [
            self.process(100 + spec * 10, spec, launcher=True),
            self.process(101 + spec * 10, spec, parent=100 + spec * 10),
        ]
        if self.duplicate_start:
            self.value["processes"].append(self.process(300 + spec, spec))
        self.changed("start", name)


@pytest.fixture
def root(tmp_path):
    root = tmp_path / "main"
    (root / "scripts").mkdir(parents=True)
    reference = Path(sessions.__file__).parent
    for name in [*(s.launcher for s in ops.SPECS), "maintenance_gate.ps1"]:
        shutil.copyfile(reference / name, root / "scripts" / name)
    (root / ".venv/Scripts").mkdir(parents=True)
    # Never runnable: launcher tests must return BEFORE attempting to spawn it.
    (root / ".venv/Scripts/python.exe").write_bytes(b"synthetic interpreter sentinel")
    (root / "data").mkdir()
    with sqlite3.connect(root / "data/property_radar.db") as connection:
        connection.execute("CREATE TABLE synthetic (value INTEGER)")
    return root


def run(backend, command="enter", **kwargs):
    return sessions.run_session(
        backend,
        command,
        Path(backend.root),
        timeout=0,
        database_probe=lambda: {"readable": True, "exclusive": False},
        gate=lambda *args, **kwargs: nullcontext(),
        **kwargs,
    )


def enter(backend):
    result, code = run(backend, execute=True, terminate_survivors=True)
    assert code == 0, result
    return result["maintenance_session"]["session_id"]


def test_normal_runtime_has_no_session_or_db_authorization(root):
    result, code = run(Backend(root), "status")
    assert code == 2 and result["overall_status"] == "HEALTHY"
    assert not result["barrier_active"] and not result["safe_for_db_maintenance"]
    assert not (root / ".maintenance").exists()


def test_default_dry_run_enter_has_policy_actions_and_zero_mutation(root):
    backend = Backend(root)
    before = list(root.rglob("*"))
    result, code = run(backend)
    assert code == 0 and result["dry_run"]
    assert result["task_policy_snapshot"][ops.SPECS[2].name]["enabled"] is False
    assert len([a for a in result["actions"] if a["operation"] == "disable_task"]) == 2
    assert not result["safe_for_db_maintenance"]
    assert backend.mutations == [] and before == list(root.rglob("*"))


def test_successful_enter_preserves_policy_and_daily_disabled(root):
    backend = Backend(root)
    identity = enter(backend)
    result, code = run(backend, "verify")
    assert code == 0 and result["safe_for_db_maintenance"] and result["restart_blocked"]
    assert result["maintenance_session"]["session_id"] == identity
    assert result["safe_for_maintenance"] == result["safe_for_db_maintenance"]
    assert result["quiesced"] and not result["worker_trees"]
    assert backend.task(ops.SPECS[2].name)["enabled"] is False
    assert all(name != ops.SPECS[2].name for _, name in backend.mutations)


def test_surviving_child_requires_separate_termination_authorization(root):
    backend = Backend(root)
    result, code = run(backend, execute=True)
    assert code == 1 and result["barrier_active"] and result["workers"]
    assert not any(op == "terminate" for op, _ in backend.mutations)
    identity = result["maintenance_session"]["session_id"]
    result, code = run(
        backend, "recover", execute=True, session_id=identity, terminate_survivors=True
    )
    assert code == 0 and result["safe_for_db_maintenance"]


def test_enter_idempotent_requires_correct_session_id(root):
    backend = Backend(root)
    identity = enter(backend)
    mutations = backend.mutations.copy()
    result, code = run(backend, execute=True)
    assert code == 1 and result["barrier_active"]
    result, code = run(backend, execute=True, session_id=identity)
    assert code == 0 and result["operation_status"] == "ALREADY_ACTIVE"
    assert backend.mutations == mutations


@pytest.mark.parametrize(
    "enabled",
    [(True, True, False), (False, True, False), (True, False, False), (False, False, False)],
)
def test_exit_restores_exact_policy_and_only_previously_running_tasks(root, enabled):
    backend = Backend(root, enabled)
    originals = {t["name"]: t["enabled"] for t in backend.value["tasks"]}
    identity = enter(backend)
    changes = backend.mutations.copy()
    result, code = run(backend, "exit", session_id=identity)
    assert code == 0 and result["dry_run"] and backend.mutations == changes
    result, code = run(
        backend, "exit", execute=True, session_id=identity, db_operation_complete=True
    )
    assert code == 0 and result["operation_status"] == "RESTORED_HEALTHY"
    assert {t["name"]: t["enabled"] for t in backend.value["tasks"]} == originals
    assert not (root / ".maintenance/active").exists()
    assert result["maintenance_session"]["phase"] == "closed"
    assert not result["safe_for_db_maintenance"]
    changes = backend.mutations.copy()
    result, code = run(
        backend, "exit", execute=True, session_id=identity, db_operation_complete=True
    )
    assert code == 0 and result["operation_status"] == "ALREADY_CLOSED"
    assert backend.mutations == changes


def test_idle_policy_restored_without_explicit_start(root):
    backend = Backend(root, running=False)
    identity = enter(backend)
    result, code = run(
        backend, "exit", execute=True, session_id=identity, db_operation_complete=True
    )
    assert code == 0 and not any(op == "start" for op, _ in backend.mutations)
    assert result["maintenance_session"]["phase"] == "closed"


def test_reboot_does_not_lose_policy_or_remove_active_barrier(root):
    identity = enter(Backend(root))
    rebooted = Backend(root, enabled=(False, False, False), running=False)
    result, code = run(rebooted, "verify")
    assert code == 0 and result["maintenance_session"]["session_id"] == identity
    assert rebooted.mutations == []
    result, code = run(
        rebooted, "exit", execute=True, session_id=identity, db_operation_complete=True
    )
    assert code == 0 and rebooted.task(ops.SPECS[2].name)["enabled"] is False


def test_exit_refuses_unreadable_database_and_retains_disabled_policy(root):
    backend = Backend(root)
    identity = enter(backend)
    mutations = backend.mutations.copy()
    result, code = sessions.run_session(
        backend,
        "exit",
        root,
        execute=True,
        session_id=identity,
        db_operation_complete=True,
        timeout=0,
        database_probe=lambda: {"readable": False},
        gate=lambda *a, **k: nullcontext(),
    )
    assert code == 1 and result["barrier_active"] and backend.mutations == mutations


def test_crash_during_policy_restore_can_resume_without_starting_disabled_daily(root):
    backend = Backend(root)
    identity = enter(backend)
    backend.crash_after = "enable"
    with pytest.raises(Crash):
        run(backend, "exit", execute=True, session_id=identity, db_operation_complete=True)
    assert sessions.SessionStore(root).read()[0]["phase"] == "restoring"
    assert not any(op == "start" for op, _ in backend.mutations)
    backend.crash_after = None
    result, code = run(
        backend, "exit", execute=True, session_id=identity, db_operation_complete=True
    )
    assert code == 0 and backend.task(ops.SPECS[2].name)["enabled"] is False


def test_exit_requires_completion_and_valid_session_id(root):
    backend = Backend(root)
    identity = enter(backend)
    mutations = backend.mutations.copy()
    for kwargs in ({"session_id": identity}, {"db_operation_complete": True}):
        result, code = run(backend, "exit", execute=True, **kwargs)
        assert code == 1 and result["barrier_active"]
    assert backend.mutations == mutations


@pytest.mark.parametrize("operation", ["disable", "stop", "terminate"])
def test_crash_after_mutation_retains_original_snapshot_and_recovers(root, operation):
    backend = Backend(root)
    backend.crash_after = operation
    with pytest.raises(Crash):
        run(backend, execute=True, terminate_survivors=True)
    store = sessions.SessionStore(root)
    session, barrier, error = store.read()
    assert barrier and not error
    assert session["task_policy_snapshot"][ops.SPECS[0].name]["enabled"] is True
    backend.crash_after = None
    result, code = run(backend, "recover")
    assert backend.mutations and result["recovery_required"] and code == 2
    result, code = run(
        backend, "recover", execute=True, session_id=session["session_id"], terminate_survivors=True
    )
    assert code == 0 and result["safe_for_db_maintenance"]


def test_crash_immediately_after_barrier_publication(root, monkeypatch):
    backend = Backend(root)
    original = sessions.SessionStore.publish

    def crash(store, value):
        original(store, value)
        raise Crash()

    monkeypatch.setattr(sessions.SessionStore, "publish", crash)
    with pytest.raises(Crash):
        run(backend, execute=True)
    session, barrier, error = sessions.SessionStore(root).read()
    assert barrier and not error and session["phase"] == "entering"
    assert backend.mutations == []
    result, code = run(
        backend, "recover", execute=True, session_id=session["session_id"], terminate_survivors=True
    )
    assert code == 0 and result["safe_for_db_maintenance"]


def test_stale_session_never_expires_automatically(root):
    backend = Backend(root)
    identity = enter(backend)
    store = sessions.SessionStore(root)
    session = store.read()[0]
    session["validated_at"] = (datetime.now(UTC) - timedelta(days=2)).isoformat()
    store.save(session)
    result, code = run(backend, "verify")
    assert code == 2 and result["stale_session"] and result["recovery_required"]
    result, code = run(backend, "recover", execute=True, session_id=identity)
    assert code == 1 and store.active.exists()
    result, code = run(
        backend, "recover", execute=True, session_id=identity, acknowledge_stale=True
    )
    assert code == 0 and not result["stale_session"]


@pytest.mark.parametrize("corruption", ["missing", "json", "policy", "root", "database", "file"])
def test_corrupt_metadata_always_blocks_and_never_removes_barrier(root, corruption):
    backend = Backend(root)
    identity = enter(backend)
    store = sessions.SessionStore(root)
    path = store.active / "session.json"
    session = store.read()[0]
    if corruption == "missing":
        path.unlink()
    elif corruption == "file":
        path.unlink()
        store.active.rmdir()
        store.active.write_text("broken")
    elif corruption == "json":
        path.write_text("{broken")
    else:
        if corruption == "policy":
            del session["task_policy_snapshot"][ops.SPECS[2].name]
        elif corruption == "root":
            session["production_root"] = str(root / "wrong")
        else:
            session["database_fingerprint"] = "wrong"
        sessions.atomic_json(path, session)
    mutations = backend.mutations.copy()
    for command in ("status", "recover", "exit", "enter"):
        result, code = run(
            backend,
            command,
            execute=command not in {"status", "recover"},
            session_id=identity,
            db_operation_complete=True,
        )
        assert code != 0 and result["barrier_active"] and not result["safe_for_db_maintenance"]
    assert backend.mutations == mutations and store.active.exists()


def test_partial_restore_failure_keeps_barrier_and_can_resume(root):
    backend = Backend(root)
    identity = enter(backend)
    backend.fail_restore = ops.SPECS[1].name
    result, code = run(
        backend, "exit", execute=True, session_id=identity, db_operation_complete=True
    )
    assert code == 1 and result["barrier_active"] and result["recovery_required"]
    assert backend.task(ops.SPECS[0].name)["enabled"] is True
    assert backend.task(ops.SPECS[1].name)["enabled"] is False
    assert not any(op == "start" for op, _ in backend.mutations)
    backend.fail_restore = None
    result, code = run(
        backend, "exit", execute=True, session_id=identity, db_operation_complete=True
    )
    assert code == 0 and result["operation_status"] == "RESTORED_HEALTHY"


def test_crash_after_atomic_release_resumes_from_archive(root, monkeypatch):
    backend = Backend(root)
    identity = enter(backend)
    original = sessions.SessionStore.release

    def crash(store, value):
        original(store, value)
        raise Crash()

    monkeypatch.setattr(sessions.SessionStore, "release", crash)
    with pytest.raises(Crash):
        run(backend, "exit", execute=True, session_id=identity, db_operation_complete=True)
    assert not (root / ".maintenance/active").exists()
    status, status_code = run(backend, "recover")
    assert status_code == 2 and status["recovery_required"]
    assert status["pending_exit_journals"][0]["session_id"] == identity
    status, status_code = run(backend, execute=True)
    assert status_code == 1 and not (root / ".maintenance/active").exists()
    result, code = run(
        backend, "exit", execute=True, session_id=identity, db_operation_complete=True
    )
    assert code == 0 and result["maintenance_session"]["phase"] == "closed"


@pytest.mark.parametrize("problem", ["duplicate", "stale", "ambiguous", "daily", "unknown-child"])
def test_known_or_ambiguous_writer_is_never_safe_without_cleanup(root, problem):
    backend = Backend(root)
    if problem == "duplicate":
        extra = backend.process(90)
    elif problem == "stale":
        extra = backend.process(90, root=r"D:\retired\krakow-property-radar")
    elif problem == "daily":
        extra = backend.process(90, spec=2)
    else:
        extra = dict(
            pid=90,
            parent_pid=11 if problem == "unknown-child" else 0,
            created="9000",
            name="python.exe",
            executable=None,
            command_line=None,
        )
    backend.value["processes"].append(extra)
    result, code = run(backend, execute=True)
    assert code == 1 and not result["safe_for_db_maintenance"]
    assert result["barrier_active"]
    assert ("terminate", 90) not in backend.mutations


def test_unrelated_python_untouched(root):
    backend = Backend(root)
    backend.value["processes"].append(
        dict(
            pid=900,
            parent_pid=0,
            created="9000",
            name="python.exe",
            executable=r"C:\Other\python.exe",
            command_line=r"C:\Other\python.exe unrelated.py",
        )
    )
    enter(backend)
    assert any(p["pid"] == 900 for p in backend.value["processes"])
    assert ("terminate", 900) not in backend.mutations


@pytest.mark.parametrize("spoof", [False, True])
def test_console_host_exemption_requires_exact_system_identity(root, spoof):
    backend = Backend(root)
    system = os.environ.get("SystemRoot", r"C:\Windows")
    executable = ntpath.join(system, "System32", "conhost.exe")
    backend.value["processes"].append(
        dict(
            pid=90,
            parent_pid=11,
            created="9000",
            name="conhost.exe",
            executable=r"C:\Other\conhost.exe" if spoof else executable,
            command_line=f"\\??\\{executable} 0xffffffff",
        )
    )
    result, _ = run(backend, "status")
    assert bool(result["ambiguous_processes"]) == spoof
    assert all(w["pid"] != 90 for w in result["workers"])
    if not spoof:
        enter(backend)
        assert ("terminate", 90) not in backend.mutations


def test_unknown_descendant_of_console_host_remains_blocker(root):
    backend = Backend(root)
    executable = ntpath.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "conhost.exe")
    backend.value["processes"] += [
        dict(
            pid=90,
            parent_pid=11,
            created="9000",
            name="conhost.exe",
            executable=executable,
            command_line=f"\\??\\{executable} 0xffffffff",
        ),
        dict(
            pid=91,
            parent_pid=90,
            created="9100",
            name="unknown.exe",
            executable=r"C:\Other\unknown.exe",
            command_line="unknown.exe",
        ),
    ]
    result, _ = run(backend, "status")
    assert any(p["pid"] == 91 for p in result["ambiguous_processes"])
    assert not any(w["terminable"] for w in result["workers"] if w["task"] == ops.SPECS[0].name)


def test_fast_periodic_restart_and_repeated_exit_use_fresh_post_release_run(root):
    backend = Backend(root)
    identity = enter(backend)
    start = backend.start_task

    def fast(name):
        start(name)
        if name == ops.SPECS[0].name:
            backend.keep_children = False
            backend.stop_task(name)

    backend.start_task = fast
    result, code = run(
        backend, "exit", execute=True, session_id=identity, db_operation_complete=True
    )
    assert code == 0 and result["maintenance_session"]["phase"] == "closed"
    changes = backend.mutations.copy()
    result, code = run(
        backend, "exit", execute=True, session_id=identity, db_operation_complete=True
    )
    assert code == 0 and backend.mutations == changes


def test_daily_enabled_anomaly_refuses_enter(root):
    backend = Backend(root, enabled=(True, True, True))
    result, code = run(backend, execute=True)
    assert code == 1 and backend.mutations == []
    assert "Daily Top Picks" in result["maintenance_blockers"][-1]


def test_legacy_start_refuses_active_barrier_even_with_enabled_tasks(root):
    backend = Backend(root, running=False)
    (root / ".maintenance/active").mkdir(parents=True)
    result, code = ops.run_operation(backend, "start", str(root), execute=True, timeout=0)
    assert code == 1 and backend.mutations == []
    assert result["operation_status"] == "REFUSED_ACTIVE_MAINTENANCE_BARRIER"


@pytest.mark.parametrize("value", [None, 1, [], {"version": 1, "session_id": 1}])
def test_unexpected_json_types_fail_closed(root, value):
    backend = Backend(root)
    enter(backend)
    sessions.atomic_json(root / ".maintenance/active/session.json", value)
    result, code = run(backend, "recover")
    assert code == 2 and result["barrier_active"] and result["recovery_required"]


@pytest.mark.parametrize("corruption", ["duplicate-key", "unknown-field", "wrong-completion"])
def test_strict_metadata_refuses_ambiguous_or_unexpected_fields(root, corruption):
    backend = Backend(root)
    enter(backend)
    path = root / ".maintenance/active/session.json"
    value = json.loads(path.read_text())
    if corruption == "duplicate-key":
        path.write_text(
            path.read_text().replace('"enabled": true', '"enabled": false, "enabled": true', 1)
        )
    elif corruption == "unknown-field":
        value["unexpected_private_field"] = "synthetic-private-sentinel"
        sessions.atomic_json(path, value)
    else:
        value["db_operation_complete"] = True
        sessions.atomic_json(path, value)
    result, code = run(backend, "recover")
    assert code == 2 and result["barrier_active"] and result["maintenance_session"] is None
    assert "synthetic-private-sentinel" not in json.dumps(result)


def test_snapshot_observer_exemption_rejects_unsupported_shell_prefix(root):
    helper = Path(ops.__file__).with_name("maintenance_windows.ps1")
    executable = r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
    process = dict(
        pid=99, parent_pid=0, created="9900", executable=executable, name="powershell.exe"
    )
    process["command_line"] = (
        f'"{executable}" -NoProfile -NonInteractive -File "{helper}" '
        f'-Operation Snapshot -ProductionRoot "{root}"'
    )
    assert not ops.inspect_processes([process], str(root))[1]
    process["command_line"] = process["command_line"].replace(
        "-NoProfile -NonInteractive", "-EncodedCommand abc"
    )
    assert ops.inspect_processes([process], str(root))[1]


def test_cli_enter_verify_exit_json_use_only_synthetic_backend(root, capsys):
    backend = Backend(root)
    base = ["--production-root", str(root), "--json"]
    assert ops.main(["enter", *base], backend) == 0
    assert json.loads(capsys.readouterr().out)["dry_run"]
    # Database skip must prevent safety even if task/process barrier succeeds.
    assert (
        ops.main(
            [
                "enter",
                *base,
                "--execute",
                "--terminate-survivors",
                "--skip-database",
                "--timeout",
                "0",
            ],
            backend,
        )
        == 1
    )
    output = json.loads(capsys.readouterr().out)
    assert output["barrier_active"] and not output["safe_for_db_maintenance"]
    identity = output["maintenance_session"]["session_id"]
    assert ops.main(["verify", *base, "--maintenance", "--skip-database"], backend) == 2
    assert not json.loads(capsys.readouterr().out)["safe_for_db_maintenance"]
    assert (
        ops.main(
            [
                "exit",
                *base,
                "--execute",
                "--session-id",
                identity,
                "--db-operation-complete",
                "--timeout",
                "0",
            ],
            backend,
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["operation_status"] == "RESTORED_HEALTHY"


def test_pid_reuse_and_process_disappearance(root):
    backend = Backend(root)
    stop = backend.stop_task

    def reused(name):
        stop(name)
        for p in backend.value["processes"]:
            p["created"] = "99999"

    backend.stop_task = reused
    result, code = run(backend, execute=True, terminate_survivors=True)
    assert code == 1 and not any(op == "terminate" for op, _ in backend.mutations)
    backend = Backend(root)
    # Use a fresh root session for disappearance via stop; existing enter resumes safely.
    backend.keep_children = False
    identity = sessions.SessionStore(root).read()[0]["session_id"]
    result, code = run(backend, execute=True, session_id=identity, terminate_survivors=True)
    assert code == 0 and not any(op == "terminate" for op, _ in backend.mutations)


@pytest.mark.parametrize("problem", ["launcher", "task", "extra-task", "snapshot-error"])
def test_unverified_restart_path_refuses_all_mutation(root, problem):
    backend = Backend(root)
    if problem == "launcher":
        (root / "scripts" / ops.SPECS[0].launcher).write_text("old launcher")
    elif problem == "task":
        backend.value["tasks"][0]["actions"][0]["arguments"] += " -Unexpected"
    elif problem == "extra-task":
        backend.value["extra_tasks"] = [{"name": "Unknown project writer"}]
    else:
        backend.value["errors"] = ["Incomplete process inspection"]
    result, code = run(backend, execute=True)
    assert code == 1 and backend.mutations == []
    assert not (root / ".maintenance/active").exists()
    assert not result["safe_for_db_maintenance"]


def test_snapshot_definition_change_never_restored(root):
    backend = Backend(root)
    identity = enter(backend)
    backend.value["tasks"][0]["actions"][0]["arguments"] += " -DryRun"
    mutations = backend.mutations.copy()
    result, code = run(
        backend, "exit", execute=True, session_id=identity, db_operation_complete=True
    )
    assert code == 1 and result["barrier_active"] and backend.mutations == mutations


def test_json_compatibility_and_metadata_contains_no_commands_or_secrets(root):
    backend = Backend(root)
    identity = enter(backend)
    result, _ = run(backend, "status")
    payload = json.dumps(result)
    for field in (
        "overall_status",
        "safe_for_maintenance",
        "maintenance_status",
        "tasks",
        "workers",
        "quiesced",
        "maintenance_blockers",
        "safe_for_db_maintenance",
        "maintenance_session",
        "barrier_active",
        "restart_blocked",
        "task_policy_snapshot",
        "recovery_required",
    ):
        assert field in json.loads(payload)
    assert identity in payload and "command_line" not in payload
    assert all("actions" not in task for task in result["tasks"])
    session_text = (root / ".maintenance/active/session.json").read_text()
    assert "arguments" not in session_text and ".env" not in session_text


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell synthetic launcher execution")
@pytest.mark.parametrize("spec", ops.SPECS)
@pytest.mark.parametrize("marker", ["directory", "corrupt-file"])
def test_real_launcher_refuses_synthetic_scheduled_restart(root, spec, marker):
    active = root / ".maintenance/active"
    active.parent.mkdir()
    if marker == "directory":
        active.mkdir()
    else:
        active.write_text("corrupt")
    shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    result = subprocess.run(
        [
            str(shell),
            "-NoProfile",
            "-NonInteractive",
            "-File",
            str(root / "scripts" / spec.launcher),
        ],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr
    assert "Maintenance barrier active; refusing to spawn writer." in result.stdout
    assert active.exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows cross-language startup gate")
def test_startup_gate_closes_check_spawn_publication_race(root):
    shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    with sessions.windows_gate(root):
        process = subprocess.Popen(
            [
                str(shell),
                "-NoProfile",
                "-NonInteractive",
                "-File",
                str(root / "scripts" / ops.SPECS[0].launcher),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        import time

        deadline = time.monotonic() + 10
        while not (root / "logs").exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert (root / "logs").exists()
        time.sleep(0.1)
        assert process.poll() is None  # The launcher is waiting at the Python-owned gate.
        # Publishing under the gate means every waiting/future launcher sees the barrier.
        (root / ".maintenance/active").mkdir(parents=True)
    stdout, stderr = process.communicate(timeout=15)
    assert process.returncode == 0, stderr
    assert "refusing to spawn writer" in stdout


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell helper")
def test_no_barrier_returns_false_without_state_creation(root):
    shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    command = ". $args[0]; Test-MaintenanceBarrier -Root $args[1]"
    # A script file preserves literal argv/path boundaries; no user-controlled shell expression.
    test = root / "test-gate.ps1"
    test.write_text(command)
    result = subprocess.run(
        [
            str(shell),
            "-NoProfile",
            "-File",
            str(test),
            str(root / "scripts/maintenance_gate.ps1"),
            str(root),
        ],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "False" and not (root / ".maintenance").exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell synthetic task environment")
def test_windows_backend_policy_roundtrip_uses_fake_cmdlets_only(root):
    # Every task/process cmdlet used by the real helper is shadowed by a fake function.
    # The state file is inside pytest's temporary root; no real scheduler calls occur.
    state_path = root / "fake-tasks.json"
    tasks = []
    for spec in ops.SPECS:
        tasks.append(
            dict(
                TaskName=spec.name,
                TaskPath="\\",
                State="Ready" if spec.enabled else "Disabled",
                Settings=dict(Enabled=spec.enabled, RestartCount=7),
                Principal="synthetic principal",
                Triggers=["synthetic trigger"],
                Actions=[
                    dict(
                        Execute="powershell.exe",
                        WorkingDirectory="",
                        Arguments=f'-NoProfile -File "{root / "scripts" / spec.launcher}"',
                    )
                ],
            )
        )
    state_path.write_text(json.dumps(tasks), encoding="utf-8")
    helper = Path(ops.__file__).with_name("maintenance_windows.ps1")
    wrapper = root / "fake-helper.ps1"
    wrapper.write_text(
        r"""
[CmdletBinding()]
param([string]$Operation, [string]$TaskName, [string]$ProductionRoot,
      [string]$ExpectedArguments, [string]$ExpectedExecutable,
      [string]$ExpectedWorkingDirectory, [switch]$Execute)
$fakeStatePath = Join-Path $PSScriptRoot 'fake-tasks.json'
$fakeTasks = Get-Content -LiteralPath $fakeStatePath -Raw | ConvertFrom-Json
function Get-ScheduledTask {
    param($TaskName, $TaskPath)
    if ($TaskName) { return $fakeTasks | Where-Object TaskName -eq $TaskName }
    return $fakeTasks
}
function Get-ScheduledTaskInfo {
    param($InputObject)
    return [pscustomobject]@{LastTaskResult=0; LastRunTime=[datetime]'2026-01-01'}
}
function Get-CimInstance { param($ClassName) return @() }
function Save-FakeTasks {
    $fakeTasks | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $fakeStatePath -Encoding UTF8
}
function Enable-ScheduledTask {
    param($InputObject)
    $InputObject.Settings.Enabled = $true; $InputObject.State = 'Ready'; Save-FakeTasks
}
function Disable-ScheduledTask {
    param($InputObject)
    $InputObject.Settings.Enabled = $false; $InputObject.State = 'Disabled'; Save-FakeTasks
}
function Start-ScheduledTask { param($InputObject) throw 'Fake refuses start in idle-policy test' }
function Stop-ScheduledTask {
    param($InputObject)
    $InputObject.State = if ($InputObject.Settings.Enabled) {'Ready'} else {'Disabled'}
    Save-FakeTasks
}
if ($Operation -eq 'DisableTask' -and
    (Test-Path -LiteralPath (Join-Path $PSScriptRoot 'fake-race'))) {
    $fakeTasks[0].Actions[0].Arguments += ' -Unexpected'
}
"""
        + "\n& '"
        + str(helper).replace("'", "''")
        + "' @PSBoundParameters\n",
        encoding="utf-8",
    )
    backend = ops.WindowsBackend(root)
    backend.helper = wrapper
    result, code = sessions.run_session(backend, "enter", root, execute=True, timeout=0)
    assert code == 0 and result["safe_for_db_maintenance"], result
    identity = result["maintenance_session"]["session_id"]
    during = json.loads(state_path.read_text(encoding="utf-8-sig"))
    assert all(t["Settings"]["Enabled"] is False for t in during)
    result, code = sessions.run_session(
        backend,
        "exit",
        root,
        execute=True,
        session_id=identity,
        db_operation_complete=True,
        timeout=0,
    )
    assert code == 0 and result["operation_status"] == "RESTORED_HEALTHY"
    after = json.loads(state_path.read_text(encoding="utf-8-sig"))
    assert after == tasks  # Actions, triggers, principal, restart setting all unchanged.
    # The low-level helper defaults to dry-run even with a valid action identity.
    planned = subprocess.run(
        [
            backend.powershell,
            "-NoProfile",
            "-File",
            str(wrapper),
            "-Operation",
            "DisableTask",
            "-TaskName",
            ops.SPECS[0].name,
            "-ExpectedArguments",
            tasks[0]["Actions"][0]["Arguments"],
            "-ExpectedExecutable",
            "powershell.exe",
        ],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert planned.returncode == 0, planned.stderr
    assert json.loads(planned.stdout)["dry_run"] is True
    assert json.loads(state_path.read_text(encoding="utf-8-sig")) == tasks
    # A task-action change between Python inspection and PowerShell dispatch refuses mutation.
    (root / "fake-race").touch()
    with pytest.raises(RuntimeError, match="DisableTask failed"):
        backend.set_task_enabled(ops.SPECS[0].name, False)
    assert json.loads(state_path.read_text(encoding="utf-8-sig")) == tasks
