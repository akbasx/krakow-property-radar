"""All operational tests use synthetic snapshots; never real tasks or process control."""

import copy
import json
import ntpath
import sqlite3
from pathlib import Path

import pytest

from scripts import maintenance as ops

ROOT = r"D:\Projects\krakow-property-radar\main"
OLD = r"D:\retired\krakow-property-radar"
BASE = r"C:\Python314\python.exe"


def tasks():
    return [
        dict(
            name=s.name,
            state="Ready" if s.enabled else "Disabled",
            enabled=s.enabled,
            last_run="before",
            last_result=0,
            error=None,
            actions=[
                dict(
                    executable="powershell.exe",
                    working_directory="",
                    arguments="-NoProfile -NonInteractive -ExecutionPolicy Bypass "
                    f'-File "{ntpath.join(ROOT, "scripts", s.launcher)}"',
                )
            ],
        )
        for s in ops.SPECS
    ]


def process(pid, parent=0, spec=0, root=ROOT, kind="python", executable=None):
    s = ops.SPECS[spec]
    exe = executable or ntpath.join(root, ".venv", "Scripts", "python.exe")
    if kind == "launcher":
        exe = r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
        command = f'"{exe}" -NoProfile -File "{ntpath.join(root, "scripts", s.launcher)}"'
    else:
        command = f'"{ntpath.join(root, ".venv", "Scripts", "python.exe")}" -m {s.module}'
    return dict(
        pid=pid,
        parent_pid=parent,
        executable=exe,
        command_line=command,
        created=str(pid * 10),
        name=ntpath.basename(exe),
    )


def healthy():
    value = dict(tasks=tasks(), processes=[])
    for index in range(2):
        pid = 10 + index * 10
        value["tasks"][index]["state"] = "Running"
        value["processes"] += [
            process(pid, spec=index, kind="launcher"),
            process(pid + 1, pid, spec=index),
            process(pid + 2, pid + 1, spec=index, executable=BASE),
        ]
    return value


class FakeBackend:
    def __init__(self, value=None):
        self.value = copy.deepcopy(value or healthy())
        self.mutations = []
        self.survive = False
        self.deny = False
        self.duplicate_start = False
        self.async_start = False

    def snapshot(self):
        return copy.deepcopy(self.value)

    def stop_task(self, name):
        self.mutations.append(("stop", name))
        spec = next(i for i, s in enumerate(ops.SPECS) if s.name == name)
        self.value["tasks"][spec]["state"] = "Ready"
        # Scheduler stops launcher only. Python children survive.
        self.value["processes"] = [
            p
            for p in self.value["processes"]
            if not (p["name"] == "powershell.exe" and ops.SPECS[spec].launcher in p["command_line"])
        ]

    def start_task(self, name):
        self.mutations.append(("start", name))
        if self.async_start:
            return
        index = next(i for i, s in enumerate(ops.SPECS) if s.name == name)
        self.value["tasks"][index]["state"] = "Running"
        self.value["tasks"][index]["last_run"] = "after"
        pid = 100 + index * 10
        self.value["processes"] += [
            process(pid, spec=index, kind="launcher"),
            process(pid + 1, pid, spec=index),
            process(pid + 2, pid + 1, spec=index, executable=BASE),
        ]
        if self.duplicate_start:
            self.value["processes"].append(process(300 + index, spec=index))

    def terminate(self, worker):
        self.mutations.append(("terminate", worker["pid"]))
        if self.deny:
            raise RuntimeError("Access denied")
        if not self.survive:
            self.value["processes"] = [
                p for p in self.value["processes"] if p["pid"] != worker["pid"]
            ]


def run(backend, command="status", **kwargs):
    return ops.run_operation(
        backend,
        command,
        ROOT,
        base_executables=[BASE],
        timeout=0,
        database_probe=lambda: {"readable": True},
        **kwargs,
    )


def test_healthy_normal_production():
    result, code = run(FakeBackend())
    assert code == 0 and result["overall_status"] == "HEALTHY"
    assert len(result["tasks"][0]["worker_trees"]) == 1
    assert len(result["workers"]) == 6  # venv redirector + base child are one tree.
    assert not result["safe_for_maintenance"]


def test_periodic_task_can_be_idle_successfully():
    value = healthy()
    value["tasks"][0]["state"] = "Ready"
    value["processes"] = value["processes"][3:]
    result, code = run(FakeBackend(value))
    assert code == 0
    assert result["tasks"][0]["health"] == "IDLE_LAST_RUN_SUCCEEDED"


@pytest.mark.parametrize("state", ["Ready", "Disabled"])
def test_task_stopped_but_child_alive(state):
    value = healthy()
    value["tasks"][0]["state"] = state
    value["processes"] = [p for p in value["processes"] if p["pid"] != 10]
    result, code = run(FakeBackend(value))
    assert code == 1 and not result["quiesced"]
    assert any(w["pid"] == 11 for w in result["workers"])


def test_duplicate_tree_and_restart_refusal():
    value = healthy()
    value["processes"].append(process(90))
    backend = FakeBackend(value)
    result, code = run(backend, "start", execute=True)
    assert code == 1 and result["duplicates"]
    assert backend.mutations == []


def test_unrelated_python_is_protected():
    value = healthy()
    value["processes"].append(
        dict(
            pid=900,
            parent_pid=0,
            name="python.exe",
            executable=BASE,
            created="9000",
            command_line=f'"{BASE}" unrelated.py',
        )
    )
    backend = FakeBackend(value)
    result, code = run(backend, "stop", execute=True)
    assert code == 2 and result["quiesced"]
    assert result["unrelated_python_pids"] == [900]
    assert ("terminate", 900) not in backend.mutations


def test_stale_root_requires_explicit_authorization():
    value = healthy()
    value["processes"].append(process(90, root=OLD))
    backend = FakeBackend(value)
    result, code = run(backend, "stop", execute=True)
    assert code == 1 and result["stale_processes"]
    assert ("terminate", 90) not in backend.mutations
    backend = FakeBackend(value)
    result, code = run(backend, "stop", execute=True, stale_roots=[OLD])
    assert code == 2 and ("terminate", 90) in backend.mutations


def test_unexpected_python_environment_never_killed():
    value = healthy()
    value["processes"][1]["executable"] = r"C:\OtherPython\python.exe"
    backend = FakeBackend(value)
    result, code = run(backend, "stop", execute=True)
    assert code == 1
    assert ("terminate", 11) not in backend.mutations
    assert result["stale_processes"]


def test_missing_worker():
    value = healthy()
    value["processes"] = value["processes"][:3]
    result, code = run(FakeBackend(value), "verify")
    assert code == 1 and result["overall_status"] == "UNHEALTHY"


def test_daily_disabled_and_never_started_or_stopped():
    backend = FakeBackend(dict(tasks=tasks(), processes=[]))
    _, code = run(backend, "start", execute=True)
    assert code == 0
    run(backend, "stop", execute=True)
    assert backend.value["tasks"][2]["state"] == "Disabled"
    assert all(name != ops.SPECS[2].name for action, name in backend.mutations)


@pytest.mark.parametrize("state", ["Ready", "Running"])
def test_daily_unexpectedly_enabled_blocks_start(state):
    value = healthy()
    value["tasks"][2].update(state=state, enabled=True)
    backend = FakeBackend(value)
    result, code = run(backend, "start", execute=True)
    assert code == 1 and backend.mutations == []
    assert any("Daily Top Picks" in w for w in result["warnings"])


def test_daily_live_child_never_killed():
    value = healthy()
    value["processes"].append(process(90, spec=2))
    backend = FakeBackend(value)
    result, code = run(backend, "stop", execute=True)
    assert code == 1 and not result["quiesced"]
    assert ("terminate", 90) not in backend.mutations


@pytest.mark.parametrize("command", ["start", "stop"])
def test_default_dry_run_does_not_mutate(command):
    backend = FakeBackend()
    result, code = run(backend, command)
    assert code == 0 and result["dry_run"]
    assert backend.mutations == []


def test_ambiguous_process_not_killed():
    value = healthy()
    value["processes"].append(
        dict(
            pid=90,
            parent_pid=0,
            name="python.exe",
            executable=None,
            command_line=None,
            created="90",
        )
    )
    backend = FakeBackend(value)
    result, code = run(backend, "stop", execute=True)
    assert code == 1 and result["ambiguous_processes"]
    assert ("terminate", 90) not in backend.mutations


def test_successful_quiesce_does_not_claim_db_safety_or_change_task_definitions():
    backend = FakeBackend()
    before = copy.deepcopy(backend.value["tasks"])
    result, code = run(backend, "stop", execute=True)
    assert code == 2 and result["quiesced"]
    assert not result["safe_for_maintenance"]
    assert ("terminate", 12) in backend.mutations and ("terminate", 11) in backend.mutations
    assert backend.mutations.index(("terminate", 12)) < backend.mutations.index(("terminate", 11))
    for original, final in zip(before, backend.value["tasks"], strict=True):
        assert original["actions"] == final["actions"]
        assert original["enabled"] == final["enabled"]


@pytest.mark.parametrize("failure", ["survive", "deny"])
def test_failed_quiesce(failure):
    backend = FakeBackend()
    setattr(backend, failure, True)
    result, code = run(backend, "stop", execute=True)
    assert code == 1 and not result["quiesced"]


def test_successful_start_verification():
    backend = FakeBackend(dict(tasks=tasks(), processes=[]))
    result, code = run(backend, "start", execute=True)
    assert code == 0 and result["operation_status"] == "STARTED_HEALTHY"
    assert len(backend.mutations) == 2


def test_start_is_idempotent_for_running_healthy_workers():
    backend = FakeBackend()
    result, code = run(backend, "start", execute=True)
    assert code == 0 and result["operation_status"] == "STARTED_HEALTHY"
    assert backend.mutations == []


def test_start_duplicate_fails():
    backend = FakeBackend(dict(tasks=tasks(), processes=[]))
    backend.duplicate_start = True
    result, code = run(backend, "start", execute=True)
    assert code == 1 and result["duplicates"]


def test_disabled_writer_is_not_enabled_by_start():
    value = dict(tasks=tasks(), processes=[])
    value["tasks"][0].update(enabled=False, state="Disabled")
    backend = FakeBackend(value)
    _, code = run(backend, "start", execute=True)
    assert code == 1 and backend.mutations == []


def test_start_cannot_use_old_last_success_before_async_run():
    backend = FakeBackend(dict(tasks=tasks(), processes=[]))
    backend.async_start = True
    result, code = run(backend, "start", execute=True)
    assert code == 1 and result["operation_status"] == "START_NOT_VERIFIED"


def test_invalid_task_definition_refuses_mutation():
    value = healthy()
    value["tasks"][0]["actions"][0]["arguments"] += " -Command arbitrary"
    backend = FakeBackend(value)
    result, code = run(backend, "stop", execute=True)
    assert code == 1 and result["operation_status"] == "REFUSED_INVALID_TASK_DEFINITION"
    assert backend.mutations == []


def test_structured_output_redacts_commands_and_task_secrets():
    value = healthy()
    value["tasks"][0]["actions"][0]["arguments"] += " private-token-value"
    result, _ = run(FakeBackend(value))
    payload = json.dumps(result)
    assert "private-token-value" not in payload
    assert "command_line" not in payload
    assert json.loads(payload)["safe_for_maintenance"] is False


def test_read_only_probe_never_creates_missing_database(tmp_path):
    path = tmp_path / "missing.db"
    assert not ops.probe_database(path)["readable"]
    assert list(tmp_path.iterdir()) == []


def test_immutable_readability_probe_preserves_database_and_sidecars(tmp_path):
    path = tmp_path / "test.db"
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE sample (id INTEGER)")
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    assert ops.probe_database(path)["readable"]
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before


def test_parent_pid_reuse_does_not_join_trees():
    value = healthy()
    value["processes"][0]["created"] = "100000"
    result, _ = run(FakeBackend(value))
    assert result["duplicates"]


def test_missing_creation_time_is_never_terminated():
    value = healthy()
    value["processes"][1]["created"] = None
    backend = FakeBackend(value)
    _, code = run(backend, "stop", execute=True)
    assert code == 1 and ("terminate", 11) not in backend.mutations


def test_disappearance_during_wait_needs_no_termination():
    class Disappearing(FakeBackend):
        def stop_task(self, name):
            super().stop_task(name)
            spec = next(s for s in ops.SPECS if s.name == name)
            self.value["processes"] = [
                p for p in self.value["processes"] if spec.module not in p["command_line"]
            ]

    backend = Disappearing()
    result, code = run(backend, "stop", execute=True)
    assert code == 2 and result["quiesced"]
    assert not any(action == "terminate" for action, _ in backend.mutations)


def test_pid_reuse_between_stop_and_inspection_never_killed():
    class Reused(FakeBackend):
        def stop_task(self, name):
            super().stop_task(name)
            for p in self.value["processes"]:
                p["created"] = str(int(p["created"]) + 10000)

    backend = Reused()
    _, code = run(backend, "stop", execute=True)
    assert code == 1
    assert not any(action == "terminate" for action, _ in backend.mutations)


def test_inspection_failure_returns_no_safety_claim():
    class Denied(FakeBackend):
        def stop_task(self, name):
            raise RuntimeError("Access denied")

    result, code = run(Denied(), "stop", execute=True)
    assert code == 1 and result["overall_status"] == "UNHEALTHY"
    assert not result["safe_for_maintenance"]


def test_cli_json_uses_fake_backend(tmp_path, capsys):
    root = tmp_path / "main"
    (root / "scripts").mkdir(parents=True)
    (root / "scripts" / ops.SPECS[0].launcher).touch()
    backend = FakeBackend(dict(tasks=tasks(), processes=[]))
    assert ops.main(["status", "--production-root", str(root), "--json"], backend) == 1
    assert json.loads(capsys.readouterr().out)["overall_status"] == "UNHEALTHY"
    assert backend.mutations == []


def test_cli_refuses_implicit_development_root(tmp_path, monkeypatch):
    monkeypatch.setattr(ops, "__file__", str(tmp_path / "operations/scripts/maintenance.py"))
    with pytest.raises(SystemExit) as exc:
        ops.main(["stop", "--execute"], FakeBackend())
    assert exc.value.code == 2


def test_runtime_bases_only_reads_venv_metadata(tmp_path):
    (tmp_path / ".venv").mkdir()
    (tmp_path / ".venv" / "pyvenv.cfg").write_text(f"home = {ntpath.dirname(BASE)}\n")
    assert ops.runtime_bases(tmp_path) == (BASE,)


def test_tokens_support_spaces_and_refuse_shell_quoting():
    assert ops.tokens('"D:\\Project With Spaces\\python.exe" -m app.telegram.control_runner') == [
        r"D:\Project With Spaces\python.exe",
        "-m",
        "app.telegram.control_runner",
    ]
    assert not ops.tokens('powershell -File "unterminated')
    assert not ops.tokens('powershell -Command `"unsafe`"')


def test_powershell_helper_contains_no_task_reconfiguration_or_process_killing():
    helper = Path(ops.__file__).with_name("maintenance_windows.ps1").read_text()
    for forbidden in [
        "Register-ScheduledTask",
        "Unregister-ScheduledTask",
        "Set-ScheduledTask",
        "Enable-ScheduledTask",
        "Disable-ScheduledTask",
        "Stop-Process",
        "taskkill",
    ]:
        assert forbidden not in helper


def test_two_python_branches_under_one_launcher_are_duplicate_workers():
    value = healthy()
    value["processes"].append(process(90, parent=10))
    result, code = run(FakeBackend(value))
    assert code == 1
    assert any(
        d.get("reason") == "Multiple Python branches in a worker tree" for d in result["duplicates"]
    )


def test_running_task_with_orphan_worker_is_unhealthy():
    value = healthy()
    value["processes"] = [p for p in value["processes"] if p["pid"] != 10]
    result, code = run(FakeBackend(value))
    assert code == 1 and not result["duplicates"]


def test_unknown_descendant_protects_tree_from_cleanup():
    value = healthy()
    value["processes"].append(
        dict(
            pid=90,
            parent_pid=12,
            created="9000",
            name="helper.exe",
            executable=r"C:\Tools\helper.exe",
            command_line="helper.exe",
        )
    )
    backend = FakeBackend(value)
    result, code = run(backend, "stop", execute=True)
    assert code == 1 and result["ambiguous_processes"]
    assert not any(
        action == "terminate" and pid in {11, 12, 90} for action, pid in backend.mutations
    )


def test_unexpected_python_arguments_are_not_cleanup_targets():
    value = healthy()
    value["processes"][1]["command_line"] += " --unexpected-option"
    backend = FakeBackend(value)
    result, code = run(backend, "stop", execute=True)
    assert code == 1 and result["stale_processes"]
    assert ("terminate", 11) not in backend.mutations


def test_grace_wait_precedes_child_termination():
    now = [0]

    class TimedBackend(FakeBackend):
        def terminate(self, worker):
            assert now[0] >= 3
            super().terminate(worker)

    backend = TimedBackend()
    result, code = ops.run_operation(
        backend,
        "stop",
        ROOT,
        execute=True,
        base_executables=[BASE],
        timeout=3,
        monotonic=lambda: now[0],
        sleep=lambda seconds: now.__setitem__(0, now[0] + seconds),
    )
    assert code == 2 and result["quiesced"]


def test_fast_successful_radar_batch_is_verified_with_fresh_task_result():
    class FastRadar(FakeBackend):
        def start_task(self, name):
            super().start_task(name)
            if name == ops.SPECS[0].name:
                self.value["tasks"][0]["state"] = "Ready"
                self.value["processes"] = [
                    p
                    for p in self.value["processes"]
                    if ops.SPECS[0].module not in p["command_line"]
                    and ops.SPECS[0].launcher not in p["command_line"]
                ]

    result, code = run(FastRadar(dict(tasks=tasks(), processes=[])), "start", execute=True)
    assert code == 0 and result["operation_status"] == "STARTED_HEALTHY"


def test_maintenance_verification_never_confuses_health_with_db_safety(tmp_path, capsys):
    root = tmp_path / "main"
    (root / "scripts").mkdir(parents=True)
    (root / "scripts" / ops.SPECS[0].launcher).touch()
    backend = FakeBackend()
    code = ops.main(
        ["verify", "--production-root", str(root), "--maintenance", "--skip-database", "--json"],
        backend,
    )
    result = json.loads(capsys.readouterr().out)
    assert code == 2 and not result["safe_for_maintenance"]
    assert result["database"]["reason"] == "Inspection skipped"
    assert backend.mutations == []


def test_wal_database_probe_preserves_active_wal_and_shm(tmp_path):
    path = tmp_path / "wal.db"
    connection = sqlite3.connect(path)
    try:
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("CREATE TABLE sample (id INTEGER)")
        connection.commit()
        before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
        assert ops.probe_database(path)["readable"]
        assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before
    finally:
        connection.close()


class KernelCall:
    """ctypes-compatible callable for kernel API tests; no native APIs are invoked."""

    def __init__(self, function):
        self.function = function

    def __call__(self, *args):
        return self.function(*args)


def fake_kernel(worker, failure=None):
    from types import SimpleNamespace

    calls = []

    def process_times(handle, created, *unused):
        created._obj.value = int(worker["created"]) + (1000 if failure == "reuse" else 0)
        return failure != "times"

    def image_name(handle, flags, buffer, size):
        buffer.value = r"C:\Other\python.exe" if failure == "image" else worker["executable"]
        return failure != "query"

    def terminate(handle, exit_code):
        calls.append(("terminate", handle))
        return failure != "terminate"

    def close(handle):
        calls.append(("close", handle))
        return True

    kernel = SimpleNamespace(
        OpenProcess=KernelCall(lambda *args: 0 if failure == "open" else 12345),
        GetProcessTimes=KernelCall(process_times),
        QueryFullProcessImageNameW=KernelCall(image_name),
        TerminateProcess=KernelCall(terminate),
        CloseHandle=KernelCall(close),
    )
    return kernel, calls


def native_fixture(monkeypatch, failure=None):
    value = healthy()
    result = ops.report(value, ROOT, base_executables=[BASE])
    worker = next(w for w in result["workers"] if w["pid"] == 12)
    backend = object.__new__(ops.WindowsBackend)
    monkeypatch.setattr(backend, "snapshot", lambda: copy.deepcopy(value))
    kernel, calls = fake_kernel(worker, failure)
    monkeypatch.setattr(ops.ctypes, "WinDLL", lambda *args, **kwargs: kernel, raising=False)
    monkeypatch.setattr(ops.ctypes, "get_last_error", lambda: 5, raising=False)
    return backend, worker, value, calls


def test_native_termination_uses_verified_handle_not_an_unchecked_pid(monkeypatch):
    backend, worker, _, calls = native_fixture(monkeypatch)
    backend.terminate(worker)
    assert calls == [("terminate", 12345), ("close", 12345)]


@pytest.mark.parametrize("failure", ["reuse", "times", "image", "query", "open"])
def test_native_identity_or_access_failure_never_terminates(monkeypatch, failure):
    backend, worker, _, calls = native_fixture(monkeypatch, failure)
    with pytest.raises(RuntimeError):
        backend.terminate(worker)
    assert not any(action == "terminate" for action, _ in calls)
    assert calls == ([] if failure == "open" else [("close", 12345)])


def test_native_termination_failure_closes_handle(monkeypatch):
    backend, worker, _, calls = native_fixture(monkeypatch, "terminate")
    with pytest.raises(RuntimeError, match="Termination failed"):
        backend.terminate(worker)
    assert calls[-1] == ("close", 12345)


@pytest.mark.parametrize("field", ["created", "executable", "command_line"])
def test_native_reinspection_identity_mismatch_is_refused(monkeypatch, field):
    backend, worker, value, calls = native_fixture(monkeypatch)
    next(p for p in value["processes"] if p["pid"] == 12)[field] = "changed"
    with pytest.raises(RuntimeError, match="identity changed"):
        backend.terminate(worker)
    assert calls == []


def test_native_process_disappears_without_termination(monkeypatch):
    backend, worker, value, calls = native_fixture(monkeypatch)
    value["processes"] = [p for p in value["processes"] if p["pid"] != 12]
    backend.terminate(worker)
    assert calls == []


def test_new_unknown_descendant_blocks_native_cleanup(monkeypatch):
    backend, worker, value, calls = native_fixture(monkeypatch)
    value["processes"].append(
        dict(
            pid=90,
            parent_pid=12,
            created="9000",
            name="helper.exe",
            executable=r"C:\Tools\helper.exe",
            command_line="helper.exe",
        )
    )
    with pytest.raises(RuntimeError, match="ambiguous"):
        backend.terminate(worker)
    assert calls == []


def test_unapproved_target_cannot_reach_native_api(monkeypatch):
    backend, worker, _, calls = native_fixture(monkeypatch)
    worker["terminable"] = False
    with pytest.raises(RuntimeError, match="not an authorized"):
        backend.terminate(worker)
    assert calls == []


@pytest.mark.parametrize(
    "prefix",
    ["-ExecutionPolicy", "Bypass", "-NoProfile -NoProfile", "-ExecutionPolicy Bypass Bypass"],
)
def test_invalid_powershell_option_sequences_are_not_approved(prefix):
    task = tasks()[0]
    script = ntpath.join(ROOT, "scripts", ops.SPECS[0].launcher)
    task["actions"][0]["arguments"] = f'{prefix} -File "{script}"'
    assert not ops.task_definition_ok(task, ops.SPECS[0], ROOT)
