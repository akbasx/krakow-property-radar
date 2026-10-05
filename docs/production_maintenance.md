# Windows production maintenance

`scripts/maintenance.py` provides reusable status, stop/quiesce, start, and
read-only verification for the existing Windows launchers. It uses only the Python
standard library and Windows ScheduledTasks/CIM APIs. It does not import the
application, load `.env`, initialize/migrate SQLite, send Telegram messages, or run
backfills. Run it as the account that owns the tasks, with process inspection/control
permissions. Access failures are reported, not bypassed.

## Commands

After an independently reviewed integration/deployment into production main:

```powershell
Set-Location -LiteralPath 'D:\Projects\krakow-property-radar\main'
.\.venv\Scripts\python.exe scripts/maintenance.py status
.\.venv\Scripts\python.exe scripts/maintenance.py status --json
.\.venv\Scripts\python.exe scripts/maintenance.py stop --dry-run --json
.\.venv\Scripts\python.exe scripts/maintenance.py stop --execute --json
.\.venv\Scripts\python.exe scripts/maintenance.py start --dry-run --json
.\.venv\Scripts\python.exe scripts/maintenance.py start --execute --json
.\.venv\Scripts\python.exe scripts/maintenance.py verify --json
.\.venv\Scripts\python.exe scripts/maintenance.py verify --maintenance --json
```

`stop` and `start` default to dry-run. Only `--execute` permits mutations;
`--execute` and `--dry-run` are mutually exclusive. Status and verify are read-only.
`--skip-database` avoids opening SQLite entirely. `--timeout SECONDS` controls each
wait phase (default 15, maximum 300); individual Windows API subprocesses have a
30-second timeout. A stop can use two wait phases plus inspection/control time.

The root resolves from this script's location, matching the launchers' convention.
An implicit root is accepted only when the directory is named `main`. When running
from a worktree, provide an absolute root explicitly:

```powershell
.\.venv\Scripts\python.exe scripts/maintenance.py status --production-root 'D:\Projects\krakow-property-radar\main' --skip-database --json
```

This example is read-only. Never run production start/stop during development.
The production root must contain the existing radar launcher. Base Python paths
are read from that root's `.venv/pyvenv.cfg`; there is no hardcoded Python installation.

## Runtime architecture and the duplicate risk

Each PowerShell launcher resolves its own root, holds an exclusive OS file handle
on its log-directory lock, and launches `.venv/Scripts/python.exe` with a known
module. The radar and Telegram launchers use `ProcessStartInfo`, a separate child
process, redirected output, and `WaitForExit`. The Windows venv executable also
launches a base-Python child: a launcher, venv redirector, and base child comprise
one intended tree. Daily Top Picks invokes Python directly and has its own lock.

The lock belongs to PowerShell. A surviving Python child does not retain that
exclusive launcher lock. Once the launcher exits, another launcher can acquire
it, even while the old child keeps working. Task Scheduler's `IgnoreNew` policy
also guards scheduled task instances, not orphaned workers. The launchers have no
cooperative child shutdown protocol or Windows Job Object tying child lifetime to
the launcher. This explains why task state and lock-file existence were insufficient
after the previous stop/restart; it is an architecture explanation, not a claim
that the exact historical process timing can be reconstructed.

The earlier deployment/backfill audit helpers outside tracked source partially
handled this with one-off process snapshots and descendant cleanup. They also
temporarily disabled tasks to prevent restarts. This tool deliberately does not
incorporate their task-policy changes or unconditionally terminate all descendants.
The existing launchers and business logic are unchanged.

[Microsoft documents Stop-ScheduledTask](https://learn.microsoft.com/en-us/powershell/module/scheduledtasks/stop-scheduledtask)
as stopping running task instances. Process identity uses the executable, command
line, parent PID, and creation time exposed by
[Win32_Process](https://learn.microsoft.com/en-us/windows/win32/cimwin32prov/win32-process).

## Task policy and health

The exact root-folder tasks inspected are:

| Task | Expected policy | Runtime expectation |
| --- | --- | --- |
| `Krakow Property Radar` | Enabled | One launcher/Python tree while Running; Ready with no worker and a successful last result is valid between periodic batches |
| `Krakow Property Radar - Telegram Control` | Enabled | Running with exactly one launcher/Python tree |
| `Krakow Property Radar - Daily Top Picks` | Disabled | Disabled, with no worker |

Status checks enabled policy, state, last result/run time, and the task action.
The action must be the documented system PowerShell invocation of the exact
production launcher, with no extra shell commands, multiple actions, or unexpected
working directory. Wrong/missing/unreadable definitions are reported; they are
never repaired. Mutations are limited to ordinary start/stop of the first two
tasks. No definitions, triggers, user context, schedules, restart settings, or
enabled flags are changed. Daily Top Picks is excluded from both mutation
allowlists. If it is enabled, running, or has a surviving child, health is bad;
start refuses and stop cannot report quiescence while its child remains.

Health is observed process liveness and task/path consistency, not an application
heartbeat, Gmail/Telegram connectivity test, or proof a busy worker is progressing.
No such heartbeat exists in the current launchers. Status prints PID, parent PID,
tree root, executable, module, and inferred launcher path. It does not claim to
inspect Python's imported source files or independently read a process's CWD.

## Ownership and cleanup

- **EXPECTED:** exact known launcher/module from the configured production root,
  with the approved interpreter and complete identity. Running health also requires
  an observed launcher in that worker tree.
- **STALE:** a recognized project launcher/module from another root, or a current
  worker with the wrong environment/arguments. Stale workers are visible even when
  cleanup is not authorized.
- **AMBIGUOUS:** identity/path visibility is incomplete, or a Python/PowerShell
  command hints at this project without matching the supported invocation. These
  processes are never automatically killed.
- **UNRELATED:** readable Python processes without a project match/hint. They are
  listed separately and never cleanup targets. The observer's own process chain
  and its read-only snapshot helper are excluded.

Cleanup requires an exact known module or launcher invocation, an approved project
root, an approved executable, and creation-time evidence. Merely being `python.exe`
or being a descendant is insufficient. Unknown interpreters, unexpected arguments,
and unidentified descendants are protected. If an unknown descendant belongs to
an observed project tree, the tree is not automatically cleaned up.

Only current production is authorized by default. Another root's workers are
reported but protected. An operator may explicitly authorize a **retired** root
with repeated `--stale-root ABSOLUTE_PATH` arguments. Never use this to authorize
an active development worktree. Worktrees such as performance and data-correctness
are not automatically authorized or touched.

Tree construction validates parent creation time and guards cycles/PID reuse.
Multiple roots and multiple Python branches under one launcher are duplicate
workers; a linear venv/base-Python pair is one worker. Orphans remain visible even
when their original launcher has disappeared.

Stop requests stop only for the two writer tasks, then waits for children to exit
naturally. There is no application-level graceful shutdown request available.
After the wait, it considers only the originally observed authorized identities,
whose tasks are now Ready/Disabled. It does not chase newly started processes.
Eligible children are handled from leaves toward parents. Before each termination,
it rechecks ownership, the tree, creation time, executable, and a command-line
fingerprint. It then opens a kernel handle, rechecks creation time and image path
on that handle, and terminates **that process only**. This avoids the unsafe
check-PID-then-kill-PID race. Disappearance is harmless; changed identity, unknown
new descendants, access denial, or termination failure causes refusal/failure.
Final inspection must show no relevant workers and no ambiguous ownership before
`quiesced` is true.

Start refuses stale/duplicate/ambiguous workers, invalid definitions, disabled
writers, active Daily Top Picks, and orphan workers under a nonrunning task.
Already running tasks are not started again. It waits for exactly one intended
tree per active task. A radar batch that completes before inspection is accepted
only with a fresh last-run timestamp and successful result, not an old success
before an asynchronous start actually runs. Start does not automatically roll back
or kill workers on failure: inspect, resolve the reported issue, and verify again.

## Database readiness: a deliberate refusal boundary

`quiesced` means no project workers or ambiguous process identities were observed
and all inspected tasks were Ready/Disabled. It is **not** permission for DB work.
An enabled task can start again on a trigger; `Stop-ScheduledTask` leaves that
schedule enabled. This tool is forbidden to change enabled policy and therefore
does not establish a restart barrier.

The optional database check uses a read-only SQLite URI with `mode=ro&immutable=1`,
opens only an existing base file, and reads schema metadata. Immutable mode avoids
creating/modifying SQLite journal, WAL, or SHM files. It ignores WAL content and
does **not** prove a consistent latest snapshot, integrity, absence of other open
connections, or exclusive access. Missing, unreadable, or invalid files fail the
probe. Do not use this probe to make a SQLite backup.

Consequently this version always returns `safe_for_maintenance: false` and
`NOT SAFE FOR DB MAINTENANCE`. It lists the specific blockers, including enabled
tasks and unproven exclusive DB access. This is intentional: a read-only process
snapshot cannot reserve an exclusive maintenance window. Even if an external
procedure has disabled tasks, this tool alone cannot prove exclusive SQLite safety.
`verify --maintenance` therefore returns nonzero. Do not infer safety from normal
runtime health, a dry-run's exit code, or `quiesced: true`.

A reviewed external maintenance procedure must establish writer exclusion and
own the DB access/backup window before any DB operation. That procedure is outside
this tool; an agent must not invent task reconfiguration to satisfy this gate.
This release provides conservative cleanup and an explicit refusal, not an
automatic deployment/backfill/backup authorization system.

## Output and exit codes

`--json` returns an object with `overall_status`, `safe_for_maintenance`,
`maintenance_status`, `quiesced`, `maintenance_blockers`, `production_root`,
`tasks`, `workers`, `duplicates`, `stale_processes`, `ambiguous_processes`,
`unrelated_python_pids`, `database`, and `warnings`. Operations also include
`command`, `dry_run`, `actions`, and `operation_status`. An inspection failure
returns `UNKNOWN`, false safety, warnings, and exit 1; unavailable detailed facts
are not fabricated. `inspection_error` records only the exception class for
diagnosis (for example, a timeout). Raw process command lines, task arguments, and exception
contents are omitted to avoid exposing credentials.

Dry-run actions are conditional plans: tasks to stop/start and initial processes
that would be considered for cleanup if they survive the wait and revalidation.
Worker rows include classification, whether cleanup is authorized, and why.
Execution may refuse a plan if identity, policy, or task state has changed.

| Exit | Meaning |
| --- | --- |
| 0 | Status/verify runtime health established; dry-run plan generated; or start verified healthy. Never implies DB safety. |
| 1 | Inspection/action failure, invalid definitions, refused start, unhealthy runtime, or failed quiescence. |
| 2 | Stop achieved observed quiescence but DB maintenance safety is unproven; `verify --maintenance` did not establish safety; also argparse usage errors. |

Automation should parse JSON and the operation status as well as the exit code.
`HEALTHY` and `UNHEALTHY` describe normal production policy; intentionally stopped
Telegram/disabled writer tasks can be quiesced while normal runtime is unhealthy.
An unsuccessful partial start/stop does not restore old task state automatically.
Inspect the latest snapshot and resolve the issue conservatively; do not repeat
starts until stale or duplicate workers have been accounted for.

## Recommended future maintenance sequence

1. Integrate this reviewed branch through the normal review/merge process. The
   implementation task must not merge, deploy, or operate production.
2. From production main run `status --json`, then `stop --dry-run --json`.
   Review definitions, policy, trees, stale paths, and ownership/refusal reasons.
3. During an independently authorized maintenance window, run
   `stop --execute --json`. Exit 2 means observed quiescence, not DB authorization;
   exit 1 means stop/cleanup has not been established.
4. Run `verify --maintenance --json`. This release deliberately refuses to
   authorize DB work. **Halt DB maintenance/deployment/backfill at this gate**
   unless a separate reviewed procedure supplies a restart barrier and exclusive
   DB/backup handling. Preserve Daily Top Picks disabled throughout.
5. Only under that independently established exclusion, perform the reviewed
   SQLite-aware backup/maintenance/deployment. Do not copy an active WAL database
   based on an immutable readability probe.
6. After the external procedure restores the original enabled policy, run
   `start --dry-run --json`, then `start --execute --json`. The tool never enables
   disabled tasks itself. Require exit 0 and `STARTED_HEALTHY`.
7. Run `verify --json`. Require exit 0, `HEALTHY`, no stale/duplicate/ambiguous
   workers, and Daily Top Picks disabled. DB readiness normally remains false
   because production writers are online again.

## Development verification

`tests/test_maintenance.py` uses synthetic task/process snapshots and mocked kernel
APIs. It never controls real tasks/processes. SQLite tests use temporary synthetic
databases, including a live WAL/SHM fixture whose bytes must remain unchanged.

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/test_maintenance.py
.\.venv\Scripts\python.exe -m ruff check .
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m pip check
git diff --check
```
