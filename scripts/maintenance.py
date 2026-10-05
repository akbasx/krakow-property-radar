"""Conservative Windows worker maintenance; mutations require --execute.

No application imports: this must never load .env, initialize SQLite, or deliver messages.
"""

import argparse
import ctypes
import hashlib
import json
import ntpath
import os
import re
import sqlite3
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class TaskSpec:
    name: str
    launcher: str
    module: str
    enabled: bool = True
    periodic: bool = False


SPECS = (
    TaskSpec(
        "Krakow Property Radar",
        "run_property_radar.ps1",
        "app.monitoring.gmail_runner",
        periodic=True,
    ),
    TaskSpec(
        "Krakow Property Radar - Telegram Control",
        "run_telegram_control.ps1",
        "app.telegram.control_runner",
    ),
    TaskSpec(
        "Krakow Property Radar - Daily Top Picks",
        "run_daily_top_picks.ps1",
        "app.monitoring.top_picks",
        enabled=False,
    ),
)


def canonical(path):
    return ntpath.normcase(ntpath.normpath(path or ""))


def trusted_powershell(path):
    expected = ntpath.join(
        os.environ.get("SystemRoot", r"C:\Windows"),
        r"System32\WindowsPowerShell\v1.0\powershell.exe",
    )
    return canonical(path) in {"powershell.exe", canonical(expected)}


def fingerprint(command):
    return hashlib.sha256((command or "").encode("utf-8")).hexdigest()


def tokens(command):
    """Accept the launchers' simple Windows argv syntax; reject complex quoting.

    Paths with spaces are supported. Shell expressions and escaped quotes are never
    interpreted. Unexpected syntax cannot become an ownership match.
    """
    if not command or '\\"' in command or any(c in command for c in "`\r\n"):
        return []
    matches = list(re.finditer(r'"([^"\n]*)"|([^\s"]+)', command))
    if re.sub(r'"([^"\n]*)"|([^\s"]+)', "", command).strip():
        return []
    return [m.group(1) if m.group(1) is not None else m.group(2) for m in matches]


def file_argument(argv):
    for index, arg in enumerate(argv[:-1]):
        if arg.lower() == "-file":
            return argv[index + 1]
    return None


def module_argument(argv):
    # Python options or shell expressions preceding -m are deliberately unsupported.
    return argv[2] if len(argv) >= 3 and argv[1] == "-m" else None


def root_for_python(path):
    suffix = r"\.venv\scripts\python.exe"
    value = canonical(path)
    return value[: -len(suffix)] if value.endswith(suffix) else None


def console_host(process):
    """A System32 console host is infrastructure, never a cleanup target.

    This exemption does not extend to its descendants, alternate executable paths,
    unreadable identities, or unexpected arguments.
    """
    executable = canonical(process.get("executable"))
    expected = canonical(
        ntpath.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "conhost.exe")
    )
    argv = tokens(process.get("command_line"))
    image = argv[0].removeprefix("\\??\\") if argv else ""
    return (
        process.get("name", "").lower() == "conhost.exe"
        and executable == expected
        and process.get("created")
        and len(argv) == 2
        and canonical(image) == expected
        and re.fullmatch(r"0x[0-9a-fA-F]{1,16}", argv[1]) is not None
    )


def task_definition_ok(task, spec, root):
    actions = task.get("actions", [])
    if len(actions) != 1:
        return False
    action = actions[0]
    if not trusted_powershell(action.get("executable")):
        return False
    argv = tokens(action.get("arguments"))
    # Accept only the documented launcher action; never execute arbitrary task actions.
    script = file_argument(argv)
    expected = ntpath.join(root, "scripts", spec.launcher)
    if canonical(script) != canonical(expected) or not argv or argv[-1] != script:
        return False
    seen = set()
    index = 0
    while index < len(argv) - 2:
        option = argv[index].lower()
        if option in seen:
            return False
        seen.add(option)
        if option in {"-noprofile", "-noninteractive"}:
            index += 1
        elif option == "-executionpolicy" and argv[index + 1].lower() == "bypass":
            index += 2
        else:
            return False
    if index != len(argv) - 2 or argv[index].lower() != "-file":
        return False
    working = action.get("working_directory")
    return not working or canonical(working) == canonical(root)


def inspect_processes(processes, root, stale_roots=(), base_executables=()):
    """Match every process independently. Descendant relationship alone never grants kill rights."""
    root = canonical(root)
    approved = {root, *(canonical(p) for p in stale_roots)}
    bases = {canonical(p) for p in base_executables}
    by_pid = {p["pid"]: p for p in processes}
    # Exclude this observer's Python redirector chain, never a generic Python process.
    observer_pids = set()
    observer = by_pid.get(os.getpid())
    if observer:
        observer_command = observer.get("command_line")
        while observer and observer["pid"] not in observer_pids:
            if observer.get("command_line") != observer_command:
                break
            observer_pids.add(observer["pid"])
            observer = by_pid.get(observer["parent_pid"])
    workers = []
    ambiguous = []
    unrelated = []
    for process in processes:
        argv = tokens(process.get("command_line"))
        executable = canonical(process.get("executable"))
        name = process.get("name", "").lower()
        python = name in {"python.exe", "pythonw.exe", "python", "python3"}
        shell = name in {"powershell.exe", "pwsh.exe"}
        if process["pid"] in observer_pids:
            continue
        if (
            shell
            and trusted_powershell(executable)
            and argv[1:4] == ["-NoProfile", "-NonInteractive", "-File"]
            and canonical(file_argument(argv))
            == canonical(str(Path(__file__).with_name("maintenance_windows.ps1")))
            and (
                argv[-2:] == ["-Operation", "Snapshot"]
                or (
                    argv[-4:-2] == ["-Operation", "Snapshot"]
                    and argv[-2] == "-ProductionRoot"
                    and canonical(argv[-1]) == root
                )
            )
        ):
            continue
        spec = None
        project_root = None
        kind = None
        if shell and (script := file_argument(argv)) and ntpath.isabs(script):
            spec = next((s for s in SPECS if ntpath.basename(script).lower() == s.launcher), None)
            if spec and ntpath.basename(ntpath.dirname(script)).lower() == "scripts":
                project_root = canonical(ntpath.dirname(ntpath.dirname(script)))
                kind = "launcher"
        elif python and (module := module_argument(argv)):
            spec = next((s for s in SPECS if module == s.module), None)
            if spec:
                project_root = root_for_python(argv[0])
                kind = "python"
        if spec and kind:
            expected_python = canonical(
                ntpath.join(project_root or root, ".venv", "Scripts", "python.exe")
            )
            identity_ok = bool(project_root in approved and process.get("created"))
            if kind == "launcher":
                action = {
                    "actions": [
                        {
                            "executable": executable,
                            "arguments": " ".join(f'"{a}"' for a in argv[1:]),
                        }
                    ]
                }
                identity_ok = identity_ok and task_definition_ok(action, spec, project_root)
            else:
                identity_ok = identity_ok and executable in {expected_python, *bases}
            classification = "EXPECTED" if project_root == root else "STALE"
            if not project_root or not executable:
                classification = "AMBIGUOUS"
            # Unknown environments/roots are visible, but never automatically terminated.
            row = {
                "pid": process["pid"],
                "parent_pid": process["parent_pid"],
                "created": process.get("created"),
                "executable": process.get("executable"),
                "command_fingerprint": fingerprint(process.get("command_line")),
                "script": ntpath.join(project_root, "scripts", spec.launcher)
                if project_root
                else None,
                "module": spec.module,
                "task": spec.name,
                "kind": kind,
                "project_root": project_root,
                "classification": classification,
                "terminable": bool(identity_ok and spec.enabled),
                "reason": (
                    "Exact launcher/module and approved project/interpreter identity"
                    if identity_ok
                    else "Unapproved path/environment or incomplete identity"
                ),
            }
            # Correct root with wrong interpreter/arguments is not a healthy worker.
            if not identity_ok or (kind == "python" and len(argv) != 3 and spec.enabled):
                row["classification"] = "STALE" if project_root else "AMBIGUOUS"
                row["terminable"] = False
                row["reason"] = "Incomplete/unapproved identity or unexpected worker arguments"
            workers.append(row)
        elif python or shell:
            relevant_hint = any(
                "app." in a
                or "property-radar" in a.lower()
                or any(canonical(a) == p or canonical(a).startswith(p + "\\") for p in approved)
                for a in argv
            )
            if not argv or not executable or relevant_hint:
                ambiguous.append(
                    {
                        "pid": process["pid"],
                        "parent_pid": process["parent_pid"],
                        "reason": "Unreadable or unrecognized Python/PowerShell identity",
                    }
                )
            elif python:
                unrelated.append(process["pid"])

    # Link only observed parents older than their children; guard PID reuse and cycles.
    identified = {w["pid"]: w for w in workers}
    for worker in workers:
        current = worker
        visited = {current["pid"]}
        while (parent := identified.get(current["parent_pid"])) is not None:
            child_facts = by_pid[current["pid"]]
            parent_facts = by_pid[parent["pid"]]
            if (
                parent["pid"] in visited
                or parent["task"] != worker["task"]
                or parent["project_root"] != worker["project_root"]
                or not parent_facts.get("created")
                or not child_facts.get("created")
                or int(parent_facts["created"]) > int(child_facts["created"])
            ):
                break
            visited.add(parent["pid"])
            current = parent
        worker["tree_pid"] = current["pid"]
        worker["depth"] = len(visited) - 1
    # Unknown descendants are not cleanup targets. Keep their identified tree alive
    # instead of orphaning them and subsequently mistaking them for unrelated processes.
    unknown_trees = set()
    for process in processes:
        if process["pid"] in identified or process["pid"] in observer_pids or console_host(process):
            continue
        current = process
        seen = {current["pid"]}
        while (parent := by_pid.get(current["parent_pid"])) is not None:
            if parent["pid"] in seen:
                break
            seen.add(parent["pid"])
            if (
                not current.get("created")
                or not parent.get("created")
                or int(parent["created"]) > int(current["created"])
            ):
                break
            if parent["pid"] in identified:
                unknown_trees.add(identified[parent["pid"]]["tree_pid"])
                ambiguous.append(
                    {
                        "pid": process["pid"],
                        "parent_pid": process["parent_pid"],
                        "reason": "Unrecognized descendant of a project worker",
                    }
                )
                break
            current = parent
    for worker in workers:
        if worker["tree_pid"] in unknown_trees:
            worker["terminable"] = False
            worker["reason"] = "Unrecognized descendant; automatic tree cleanup refused"
    return workers, ambiguous, unrelated


def report(snapshot, root, stale_roots=(), base_executables=(), database=None):
    workers, ambiguous, unrelated = inspect_processes(
        snapshot["processes"], root, stale_roots, base_executables
    )
    warnings = list(snapshot.get("errors", []))
    tasks = []
    duplicates = []
    for spec in SPECS:
        task = next(
            (t.copy() for t in snapshot["tasks"] if t["name"] == spec.name),
            {
                "name": spec.name,
                "state": "Unknown",
                "enabled": None,
                "actions": [],
                "error": "Task missing",
            },
        )
        task["expected_enabled"] = spec.enabled
        task["definition_ok"] = task_definition_ok(task, spec, root)
        trees = {w["tree_pid"] for w in workers if w["task"] == spec.name}
        python_trees = {
            w["tree_pid"] for w in workers if w["task"] == spec.name and w["kind"] == "python"
        }
        launcher_trees = {
            w["tree_pid"] for w in workers if w["task"] == spec.name and w["kind"] == "launcher"
        }
        task["worker_trees"] = sorted(trees)
        if len(trees) > 1:
            duplicates.append({"task": spec.name, "tree_pids": sorted(trees)})
        # A redirector and its base child form a linear chain. Two Python leaves
        # under one launcher mean two workers even when there is only one tree root.
        python_workers = [w for w in workers if w["task"] == spec.name and w["kind"] == "python"]
        python_parents = {w["parent_pid"] for w in python_workers}
        leaves = [w for w in python_workers if w["pid"] not in python_parents]
        if len(leaves) > len(python_trees):
            duplicates.append(
                {
                    "task": spec.name,
                    "tree_pids": sorted(trees),
                    "reason": "Multiple Python branches in a worker tree",
                }
            )
        if task.get("error") or not task["definition_ok"]:
            warnings.append(f"{spec.name}: task inspection/definition invalid")
        if task.get("enabled") != spec.enabled:
            warnings.append(f"{spec.name}: unexpected enabled policy")
        state = task["state"]
        if not spec.enabled:
            if state != "Disabled" or trees:
                warnings.append(f"{spec.name}: Daily Top Picks unexpectedly active")
        elif state == "Running":
            if len(trees) != 1 or len(python_trees) != 1 or launcher_trees != trees:
                warnings.append(f"{spec.name}: expected exactly one Python worker tree")
        elif spec.periodic and state == "Ready" and not trees and task.get("last_result") == 0:
            task["health"] = "IDLE_LAST_RUN_SUCCEEDED"
        else:
            warnings.append(f"{spec.name}: missing worker or inconsistent task state")
        # Redact arbitrary task arguments; return only approved definition facts.
        task.pop("actions", None)
        task["expected_script"] = ntpath.join(root, "scripts", spec.launcher)
        tasks.append(task)
    stale = [w for w in workers if w["classification"] != "EXPECTED"]
    if stale:
        warnings.append("Stale/ambiguous project workers remain")
    if duplicates:
        warnings.append("Duplicate worker trees detected")
    if ambiguous:
        warnings.append("Process ownership/visibility is ambiguous; no automatic termination")
    stopped = all(t["state"] in {"Ready", "Disabled"} and not t.get("error") for t in tasks)
    quiesced = stopped and not workers and not ambiguous and not snapshot.get("errors")
    blockers = []
    if not quiesced:
        blockers.append("Quiescence has not been established")
    if any(t.get("enabled") is not False for t in tasks):
        blockers.append("Enabled Scheduled Tasks can restart writers; schedules are preserved")
    if not all(t["definition_ok"] for t in tasks):
        blockers.append("Task definitions/inspection are invalid")
    if not database or not database.get("readable"):
        blockers.append("Read-only database readability has not been established")
    # Read-only inspection cannot prove no other handle/writer exists, nor reserve a window.
    blockers.append("Exclusive DB access is unproven by read-only inspection")
    return {
        "overall_status": "HEALTHY" if not warnings else "UNHEALTHY",
        "safe_for_maintenance": False,
        "maintenance_status": "NOT SAFE FOR DB MAINTENANCE",
        "quiesced": bool(quiesced),
        "maintenance_blockers": blockers,
        "production_root": root,
        "tasks": tasks,
        "workers": workers,
        "duplicates": duplicates,
        "stale_processes": stale,
        "ambiguous_processes": ambiguous,
        "unrelated_python_pids": unrelated,
        "warnings": warnings,
        "database": database or {"readable": False, "reason": "Not inspected"},
    }


def probe_database(path):
    """No creation, journals, WAL/SHM writes, locks, or initialization.

    immutable prevents SQLite from creating shared-memory sidecars. It ignores WAL,
    so this is a readability probe, never an integrity/consistency/exclusivity claim.
    """
    if not path.is_file():
        return {"readable": False, "reason": "Database file missing"}
    try:
        connection = sqlite3.connect(
            path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True, timeout=0
        )
        try:
            connection.execute("SELECT name FROM sqlite_schema LIMIT 1").fetchall()
        finally:
            connection.close()
        return {
            "readable": True,
            "exclusive": False,
            "reason": "Immutable base-file readability only; WAL is not inspected",
        }
    except sqlite3.Error, OSError:
        return {"readable": False, "reason": "Read-only database probe failed"}


class WindowsBackend:
    def __init__(self, root=None):
        if os.name != "nt":
            raise RuntimeError("Windows is required")
        self.helper = Path(__file__).with_name("maintenance_windows.ps1")
        self.root = root
        self.powershell = str(
            Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        )

    def _call(self, operation, task=None):
        argv = [
            self.powershell,
            "-NoProfile",
            "-NonInteractive",
            "-File",
            str(self.helper),
            "-Operation",
            operation,
        ]
        if task:
            if task not in {s.name for s in SPECS} or (
                operation == "StartTask" and task == SPECS[-1].name
            ):
                raise RuntimeError("Task is outside writer allowlist")
            argv.extend(["-TaskName", task, "-Execute"])
            if not self.root:
                raise RuntimeError("Explicit production root required for task mutation")
            snapshot = self.snapshot()
            matches = [t for t in snapshot["tasks"] if t["name"] == task]
            spec = next(s for s in SPECS if s.name == task)
            if (
                len(matches) != 1
                or matches[0].get("error")
                or not task_definition_ok(matches[0], spec, str(self.root))
            ):
                raise RuntimeError("Fresh task identity invalid; refusing mutation")
            action = matches[0]["actions"][0]
            # Recheck the SAME approved action in PowerShell immediately before mutation.
            argv.extend(
                [
                    "-ExpectedArguments",
                    action["arguments"],
                    "-ExpectedExecutable",
                    action["executable"],
                ]
            )
            if action.get("working_directory"):
                argv.extend(["-ExpectedWorkingDirectory", action["working_directory"]])
        if operation == "Snapshot" and self.root:
            argv.extend(["-ProductionRoot", str(self.root)])
        result = subprocess.run(
            argv,
            capture_output=True,
            encoding="utf-8-sig",
            timeout=30,
            check=False,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        if result.returncode:
            raise RuntimeError(f"{operation} failed (details suppressed)")
        return result.stdout

    def snapshot(self):
        return json.loads(self._call("Snapshot"))

    def stop_task(self, name):
        self._call("StopTask", name)

    def start_task(self, name):
        self._call("StartTask", name)

    def set_task_enabled(self, name, enabled):
        self._call("EnableTask" if enabled else "DisableTask", name)

    def terminate(self, worker):
        """Revalidate identity, then pin a kernel handle before terminating that process only."""
        if not worker["terminable"]:
            raise RuntimeError("Process is not an authorized cleanup target")
        processes = self.snapshot()["processes"]
        current = next((p for p in processes if p["pid"] == worker["pid"]), None)
        if current is None:
            return  # Disappeared naturally.
        if (
            current.get("created") != worker["created"]
            or canonical(current.get("executable")) != canonical(worker["executable"])
            or fingerprint(current.get("command_line")) != worker["command_fingerprint"]
        ):
            raise RuntimeError("Process identity changed; refusing termination")
        # Recheck the whole observed tree before each termination. A new, unknown
        # descendant since the initial inspection must not be orphaned by cleanup.
        fresh, _, _ = inspect_processes(
            processes, worker["project_root"], base_executables=[worker["executable"]]
        )
        fresh_worker = next((w for w in fresh if w["pid"] == worker["pid"]), None)
        if not fresh_worker or not fresh_worker["terminable"]:
            raise RuntimeError("Process tree identity became ambiguous; refusing termination")
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
        kernel.OpenProcess.restype = ctypes.c_void_p
        kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel.GetProcessTimes.argtypes = [ctypes.c_void_p, *([ctypes.c_void_p] * 4)]
        kernel.QueryFullProcessImageNameW.argtypes = [
            ctypes.c_void_p,
            ctypes.c_ulong,
            ctypes.c_wchar_p,
            ctypes.c_void_p,
        ]
        kernel.TerminateProcess.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        handle = kernel.OpenProcess(0x1000 | 0x0001, False, worker["pid"])
        if not handle:
            if ctypes.get_last_error() == 87:
                return  # No such PID.
            raise RuntimeError("Cannot open process; refusing termination")
        try:
            times = [ctypes.c_ulonglong() for _ in range(4)]
            if not kernel.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
                raise RuntimeError("Cannot verify process creation time")
            # CIM DateTime has microsecond precision; FILETIME has 100 ns precision.
            if times[0].value // 10 != int(worker["created"]) // 10:
                raise RuntimeError("PID was reused; refusing termination")
            buffer = ctypes.create_unicode_buffer(32768)
            size = ctypes.c_ulong(len(buffer))
            if not kernel.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
                raise RuntimeError("Cannot verify executable")
            if canonical(buffer.value) != canonical(worker["executable"]):
                raise RuntimeError("Executable changed; refusing termination")
            if not kernel.TerminateProcess(handle, 1):
                raise RuntimeError("Termination failed")
        finally:
            kernel.CloseHandle(handle)


def run_operation(
    backend,
    command,
    root,
    *,
    execute=False,
    stale_roots=(),
    base_executables=(),
    timeout=15,
    poll=1,
    database_probe=lambda: None,
    sleep=time.sleep,
    monotonic=time.monotonic,
):
    def inspect():
        return report(backend.snapshot(), root, stale_roots, base_executables, database_probe())

    result = inspect()
    result["command"] = command
    result["dry_run"] = command in {"stop", "start"} and not execute
    result["actions"] = []
    if command not in {"stop", "start"}:
        return result, (0 if result["overall_status"] == "HEALTHY" else 1)
    writers = [t for t in result["tasks"] if t["expected_enabled"]]
    targets = [w for w in result["workers"] if w["terminable"]]
    if command == "stop":
        result["actions"] = [{"operation": "stop_task", "task": t["name"]} for t in writers]
        result["actions"] += [
            {"operation": "terminate_if_survives_wait", "pid": w["pid"], "reason": w["reason"]}
            for w in targets
        ]
    else:
        result["actions"] = [
            {"operation": "start_task", "task": t["name"]}
            for t in writers
            if t["enabled"] and t["state"] != "Running"
        ]
    if not execute:
        result["operation_status"] = "DRY_RUN"
        return result, 0 if all(t["definition_ok"] for t in writers) else 1
    # Refuse actions on wrong/missing task definitions; do not silently repair them.
    if not all(t["definition_ok"] and not t.get("error") for t in writers):
        result["operation_status"] = "REFUSED_INVALID_TASK_DEFINITION"
        return result, 1
    if command == "start":
        try:
            from .maintenance_session import SessionStore
        except ImportError:
            from maintenance_session import SessionStore
        if SessionStore(root).read()[1]:
            result["operation_status"] = "REFUSED_ACTIVE_MAINTENANCE_BARRIER"
            return result, 1
        daily = result["tasks"][-1]
        if (
            not all(t["enabled"] for t in writers)
            or daily["enabled"] is not False
            or daily["state"] != "Disabled"
            or not daily["definition_ok"]
            or result["stale_processes"]
            or result["duplicates"]
            or result["ambiguous_processes"]
            or any(t["state"] != "Running" and t["worker_trees"] for t in writers)
        ):
            result["operation_status"] = "REFUSED_UNSAFE_START"
            return result, 1
    actions = result["actions"]
    errors = []
    observed = False
    try:
        for action in actions:
            if action["operation"] == "stop_task":
                backend.stop_task(action["task"])
            elif action["operation"] == "start_task":
                backend.start_task(action["task"])
        deadline = monotonic() + timeout
        started_names = {a["task"] for a in actions if a["operation"] == "start_task"}
        initial_runs = {t["name"]: t.get("last_run") for t in writers}
        while True:
            result = inspect()
            if command == "stop" and result["quiesced"]:
                break
            if command == "start" and result["overall_status"] == "HEALTHY":
                # A Ready/last-success state before the async start runs is not proof.
                observed = all(
                    t["state"] == "Running"
                    or (
                        t["name"] not in started_names
                        or (
                            t.get("last_run") != initial_runs.get(t["name"])
                            and t.get("last_result") == 0
                        )
                    )
                    for t in result["tasks"]
                    if t["expected_enabled"]
                )
                if observed:
                    break
            if monotonic() >= deadline:
                break
            sleep(poll)
        if command == "stop":
            # Only terminate initial identities, still independently recognized now.
            original = {(w["pid"], w["created"]) for w in targets}
            for worker in sorted(result["workers"], key=lambda w: w["depth"], reverse=True):
                if not worker["terminable"] or (worker["pid"], worker["created"]) not in original:
                    continue
                # A task that is still Running/Queued may have restarted; do not chase it.
                task = next(t for t in result["tasks"] if t["name"] == worker["task"])
                if task["state"] not in {"Ready", "Disabled"}:
                    errors.append("Task remains active; refusing child cleanup")
                    continue
                backend.terminate(worker)
            deadline = monotonic() + timeout
            while True:
                result = inspect()
                if result["quiesced"] or monotonic() >= deadline:
                    break
                sleep(poll)
    except OSError, RuntimeError, ValueError, subprocess.SubprocessError:
        errors.append("Operation/inspection failed; identity or access could not be verified")
        # Never report the pre-operation snapshot as final health after an error.
        try:
            result = inspect()
        except OSError, RuntimeError, ValueError, subprocess.SubprocessError:
            result["overall_status"] = "UNKNOWN"
            result["quiesced"] = False
    result.update(command=command, dry_run=False, actions=actions)
    result["warnings"].extend(errors)
    if errors:
        result["overall_status"] = "UNHEALTHY"
    if command == "stop":
        result["operation_status"] = "QUIESCED" if result["quiesced"] else "NOT_QUIESCED"
        # Exit 2 deliberately prevents a deployment script treating this as DB authorization.
        return result, 2 if result["quiesced"] and not errors else 1
    success = not errors and result["overall_status"] == "HEALTHY" and observed
    result["operation_status"] = "STARTED_HEALTHY" if success else "START_NOT_VERIFIED"
    return result, 0 if success else 1


def runtime_bases(root):
    """Read only venv metadata, not secrets/environment or application configuration."""
    config = Path(root) / ".venv" / "pyvenv.cfg"
    if not config.is_file():
        return ()
    values = dict(line.split(" = ", 1) for line in config.read_text().splitlines() if " = " in line)
    return tuple(
        p
        for p in (
            values.get("executable"),
            ntpath.join(values["home"], "python.exe") if values.get("home") else None,
        )
        if p
    )


def main(argv=None, backend=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "command", choices=["status", "verify", "stop", "start", "enter", "exit", "recover"]
    )
    parser.add_argument("--session-id", help="Required to mutate/resume an existing session")
    parser.add_argument("--db-operation-complete", action="store_true")
    parser.add_argument("--acknowledge-stale", action="store_true")
    parser.add_argument(
        "--terminate-survivors",
        action="store_true",
        help="Authorize identity-pinned cleanup after graceful wait (enter/recover)",
    )
    parser.add_argument("--production-root", type=Path)
    parser.add_argument(
        "--stale-root",
        type=Path,
        action="append",
        default=[],
        help="Explicitly authorize cleanup of this retired root (not a dev worktree)",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--execute", action="store_true")
    mode.add_argument("--dry-run", action="store_true")
    parser.add_argument("--json", action="store_true")
    parser.add_argument(
        "--skip-database",
        action="store_true",
        help="Inspect tasks/processes without opening the database",
    )
    parser.add_argument(
        "--maintenance",
        action="store_true",
        help="Verify DB readiness instead of runtime health (verify only)",
    )
    parser.add_argument("--timeout", type=float, default=15)
    args = parser.parse_args(argv)
    if args.timeout < 0 or args.timeout > 300 or not float("-inf") < args.timeout < float("inf"):
        parser.error("--timeout must be finite and between 0 and 300 seconds")
    if args.execute and args.command not in {"stop", "start", "enter", "exit", "recover"}:
        parser.error("--execute applies only to stop/start/enter/exit/recover")
    if args.terminate_survivors and args.command not in {"enter", "recover"}:
        parser.error("--terminate-survivors applies only to enter/recover")
    if args.db_operation_complete and args.command != "exit":
        parser.error("--db-operation-complete applies only to exit")
    if args.maintenance and args.command != "verify":
        parser.error("--maintenance applies only to verify")
    root = args.production_root or Path(__file__).resolve().parents[1]
    if not root.is_absolute() or (args.production_root is None and root.name.lower() != "main"):
        parser.error("Pass an absolute --production-root when running outside production main")
    if not (root / "scripts" / SPECS[0].launcher).is_file():
        parser.error("Production root does not contain the expected launcher")
    if any(not p.is_absolute() for p in args.stale_root):
        parser.error("--stale-root must be absolute")
    try:
        actual_backend = backend or WindowsBackend(root)
        probe = (
            (lambda: {"readable": False, "reason": "Inspection skipped"})
            if args.skip_database
            else lambda: probe_database(root / "data/property_radar.db")
        )
        if args.command in {"status", "verify", "enter", "exit", "recover"}:
            try:
                from .maintenance_session import run_session
            except ImportError:
                from maintenance_session import run_session
            result, code = run_session(
                actual_backend,
                args.command,
                root,
                execute=args.execute,
                session_id=args.session_id,
                db_operation_complete=args.db_operation_complete,
                acknowledge_stale=args.acknowledge_stale,
                terminate_survivors=args.terminate_survivors,
                stale_roots=[str(p) for p in args.stale_root],
                base_executables=runtime_bases(root),
                timeout=args.timeout,
                database_probe=probe,
            )
            if args.command in {"status", "verify"} and not args.maintenance:
                code = 0 if result["overall_status"] in {"HEALTHY", "MAINTENANCE_READY"} else 1
        else:
            # Legacy stop/start remain V1 behavior and never authorize database work.
            result, code = run_operation(
                actual_backend,
                args.command,
                str(root),
                execute=args.execute,
                stale_roots=[str(p) for p in args.stale_root],
                base_executables=runtime_bases(root),
                timeout=args.timeout,
                database_probe=probe,
            )
        if args.maintenance:
            code = 0 if result["safe_for_maintenance"] else 2
    except (
        OSError,
        RuntimeError,
        ValueError,
        KeyError,
        TypeError,
        subprocess.SubprocessError,
    ) as error:
        result = {
            "overall_status": "UNKNOWN",
            "safe_for_maintenance": False,
            "safe_for_db_maintenance": False,
            "maintenance_status": "NOT SAFE FOR DB MAINTENANCE",
            "warnings": ["Inspection failed; no safety/health conclusion is available"],
            "inspection_error": type(error).__name__,
        }
        code = 1
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print(f"{result['overall_status']} | {result['maintenance_status']}")
        if result.get("safety_scope"):
            print(f"Scope: {result['safety_scope']}")
        if session := result.get("maintenance_session"):
            print(f"Session: {session['session_id']} | phase={session['phase']}")
        for journal in result.get("pending_exit_journals", []):
            print(f"Pending exit: {journal['session_id']} | phase={journal['phase']}")
        if result.get("recovery_advice"):
            print(result["recovery_advice"])
        for task in result.get("tasks", []):
            print(
                f"Task: {task['name']} | {task['state']} | enabled={task['enabled']} "
                f"expected={task['expected_enabled']} | definition_ok={task['definition_ok']}"
            )
        for worker in result.get("workers", []):
            print(
                f"{worker['classification']} {worker['kind']} PID={worker['pid']} "
                f"PPID={worker['parent_pid']} tree={worker['tree_pid']} "
                f"exe={worker['executable']} script={worker['script']}"
            )
        for action in result.get("actions", []):
            print(f"{'Would' if result.get('dry_run') else 'Planned'}: {json.dumps(action)}")
        for warning in result.get("warnings", []) + result.get("maintenance_blockers", []):
            print(f"Warning: {warning}")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
