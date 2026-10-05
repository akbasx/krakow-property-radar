# Windows production maintenance: barrier sessions (Operations V2)

This extends Operations V1 (`51229494189a3cbe93095844288d3185abff6bce`).
Only operations and launchers change. Development validation uses synthetic
tasks/processes, temporary SQLite files, and mocked Task Scheduler cmdlets.
No production task, process, database, environment, or business logic mutation is
part of this implementation.

## Why V1 could not authorize DB maintenance

The code's chain is Scheduled Task → PowerShell launcher → exclusive launcher
lock in `logs` → separate Python process (venv redirector plus base Python child)
→ SQLAlchemy/SQLite. PowerShell owns `FileShare.None`, not the worker. Normally
radar/control launchers wait for Python and release the lock in `finally`.
Forcibly stopping a launcher can release its lock while a Python child continues.
Daily Top Picks also has a delivery lock and intentionally remains disabled.
Scheduler Ready/Disabled state never proves absence of child writers.

V1 observed quiescence without disabling tasks or reserving a restart barrier.
A trigger/new launcher could recreate a writer between inspection and DB work.
Read-only SQLite inspection also cannot reserve exclusive DB access. V1 therefore
always refused DB authorization; this was deliberate.

Application engines use the relative default `data/property_radar.db`; launchers
set the working directory to the production root. Engine creation is initially
unconnected, but application initialization can create schema/apply additive SQL.
Operations import no application modules, read no `.env`, and never initialize
or migrate SQLite. This interface targets that fixed DB path. A deployment with
a different database architecture requires review first.

## Barrier architecture and scope

Three controls close the supported restart path:

1. Publish `.maintenance/active/session.json`, containing the original task
   policy, **before** task/runtime changes. Publication is an atomic same-volume
   directory rename. Any object at `active` blocks all three launchers, even when
   metadata is missing/corrupt. Time never expires/deletes the barrier.
2. Temporarily disable every enabled allowlisted task and stop active tasks.
   Change only enabled/runtime state. Never rewrite triggers, principals, task
   actions, schedules, or restart settings. Discover additional project task
   actions read-only and refuse; never auto-modify those additional tasks.
3. Share a root-specific Windows **global named mutex** between Python and all
   launchers. Launchers hold it through barrier check and child `Process.Start`,
   then release before waiting for Python. Enter publishes and exit releases
   under the same gate. This closes the check→spawn/publication race. Abandoned
   gates are acquired, but their marker is never cleared. A separate control
   mutex serializes enter/exit/recovery across tools and Windows sessions.

Launcher checks are local, fast, and deterministic: no network, secrets,
application imports, metadata parsing, or stale-marker removal. Corrupt/redirected
state directories, access errors, unavailable gates, or a missing helper prevent
spawning. With no maintenance state, normal launching continues. Existing worker
and delivery locks remain. Daily Top Picks uses asynchronous stdout/stderr
readers so its startup gate is released immediately after child creation.

Operations compare installed launcher/helper text with **versioned SHA-256
fingerprints**, validate exact task actions/root, interpreter presence, path
redirects, process identities/trees, and additional restart paths. An old
production install cannot pass because a new development tool is used. Intentional
launcher changes must update `LAUNCHER_HASHES` in `maintenance_session.py` and
pass installation tests; newline style/BOM do not affect fingerprints.
Task mutation re-reads the approved action in Python and compares it again inside
PowerShell immediately before changing that exact task. Arbitrary task actions
are never invoked. The internal PowerShell helper also defaults to dry-run.

Keep `.maintenance` under the same trusted local permissions as production code.
Do not delete/move it during deployment, Git clean/reset, or log cleanup. It is
Git-ignored. Administrative tampering, malware, arbitrary new external schedulers,
and bypassing launchers with direct Python/SQL commands are outside this
cooperative barrier. Operators must not run manual project writers/unreviewed DB
tools during the window. The tool blocks observed ambiguous/manual project
writers, but it does not intercept every possible future external invocation.

## Strict SAFE contract and SQLite limitations

`SAFE FOR DB MAINTENANCE` requires all of these:

- A valid root/DB-bound active session with a complete original policy and a
  validation timestamp within 24 hours; explicit revalidation of stale state.
- An active durable barrier and verified installation of every launcher guard.
- All three tasks have approved actions, are disabled/stopped, and no additional
  project task restart path is discovered.
- Complete process visibility and quiescence: no expected, stale, duplicate,
  or ambiguous project writer/unknown descendant remains.
- Verified production/interpreter paths without symlink/junction redirection.
- SQLite base-file schema readability via `mode=ro&immutable=1`, no interrupted
  exit journal, and no other known blocker.

Uncertainty always means `NOT SAFE FOR DB MAINTENANCE`, explicit blockers, and a
nonzero maintenance verification result. SAFE means **controlled Property Radar
task/launcher writers are quiescent and their restart path is blocked**. It does
not mean mathematically exclusive ownership against every SQLite client. Both
JSON and human output include that scope.

The immutable probe creates no DB/journal/WAL/SHM files, performs no write or lock
transaction, ignores WAL, and closes immediately. It proves basic base-file
structural readability, not a current consistent WAL snapshot or full integrity.
It reserves no filesystem/SQLite lock. Connection pools belong to Python;
launcher lock release cannot close them.

Take a separately authorized backup with SQLite's
[online backup API](https://sqlite.org/backup.html) or CLI `.backup`. Verify the
destination with `PRAGMA integrity_check` and application checks. Never copy only
the main file of an active WAL database; see
[SQLite WAL documentation](https://sqlite.org/wal.html).
For corrective SQL/migrations, the authorized operation may acquire
`BEGIN IMMEDIATE` on **its own connection**, keep it through the operation, and
refuse on SQLITE_BUSY. Taking/releasing a probe lock provides no later guarantee.
In WAL, `BEGIN EXCLUSIVE` does not exclude readers; see
[SQLite transaction semantics](https://sqlite.org/lang_transaction.html).
No generic write/transaction guard is introduced just to prove readiness, and
no all-reader or network-filesystem exclusivity claim is made.

## Commands and session lifecycle

Run from production `main`, or provide an explicit absolute `--production-root`.
These are **future authorized execution** examples, not development actions:

```powershell
.\.venv\Scripts\python.exe scripts/maintenance.py status --json
.\.venv\Scripts\python.exe scripts/maintenance.py enter --dry-run --json
.\.venv\Scripts\python.exe scripts/maintenance.py enter --execute --json
.\.venv\Scripts\python.exe scripts/maintenance.py verify --maintenance --json
.\.venv\Scripts\python.exe scripts/maintenance.py recover --json
.\.venv\Scripts\python.exe scripts/maintenance.py exit --dry-run --session-id ID --json
.\.venv\Scripts\python.exe scripts/maintenance.py exit --execute --session-id ID --db-operation-complete --json
.\.venv\Scripts\python.exe scripts/maintenance.py verify --json
```

Enter/status JSON supplies `maintenance_session.session_id`, a UUID. Use that
exact ID when mutating an existing session. Initial enter needs no ID. Repeated
enter with matching ID is idempotent; omitted/wrong ID refuses. Every mutation
defaults to dry-run. `--execute` is required for session publication, task
changes, cleanup, policy restore, and recovery. Dry-run creates no state,
temporary files, directories, locks, or task/process changes. It displays policy,
disable/stop actions, process cleanup candidates, barrier location, restore plan,
and actual blockers; it never grants SAFE from a hypothetical plan.

### Enter

Capture all three tasks' enabled/disabled and running/idle states, last run, and
action fingerprints. Publish the full session with flushed atomic JSON writes
and atomic directory rename. Disable tasks, revalidate actions, stop active
tasks, wait (`--timeout`, default 15 seconds), and inspect trees independently of
Scheduler state. Verify every readiness condition. Blocked enter retains the
barrier and original snapshot.

Enter does not force-kill by default. After inspecting surviving children,
separately authorize conservative cleanup for the maintenance window:

```powershell
.\.venv\Scripts\python.exe scripts/maintenance.py recover --execute --session-id ID --terminate-survivors --json
```

Only initially observed, independently attributable identities are eligible.
Cleanup preserves V1's creation-time/command/executable checks and pinned kernel
handle PID-reuse protection. Revalidate descendants before each termination,
never chase new identities, never kill generic Python/ambiguous processes, and
never terminate a Daily Top Picks Python child. Explicit `--stale-root` permits
a reviewed retired root, never an active development worktree. Unknown roots,
arguments, interpreters, and surviving identities remain blockers.

### Exit and exact task-policy restoration

Require matching session ID and `--db-operation-complete`. Verify quiescence and
DB structural readability, persist completion, then restore each captured enabled
bit **while the barrier remains active**. Wait for triggered refusing launchers
to leave. Recheck visibility/policy under the startup gate, then atomically rename
`active` to `archive/ID`. This is the release point; DB work must already be
finished. The archive is a durable restart journal.

Explicitly start only enabled radar/control tasks that were Running/Queued before
maintenance. Originally idle tasks resume their own schedules; originally
disabled tasks remain disabled. Daily Top Picks is never explicitly started and
remains disabled. An enabled Daily Top Picks preflight policy refuses new enter;
metadata claiming enabled Daily Top Picks refuses restoration too.
Verify worker trees, fresh completed periodic runs, duplicates, stale/ambiguous
paths, and captured policy before marking the archive closed. Repeated exit with
the same closed ID verifies runtime health without repeating mutations. V1
default-policy warnings may differ from an intentionally captured disabled task;
`RESTORED_HEALTHY` verifies the captured policy.

### Crash, reboot, and recovery

| Failure point | Durable state and safe next action |
| --- | --- |
| Before publication | Tasks unchanged; prepared directory is not an active barrier. |
| After publication/disable/stop | Original policy remains in `active`; launchers refuse across tool death/reboot. Inspect, then `recover --execute --session-id ID` to resume enter. |
| During DB work | Keep blocked. Exit only after DB work and backup validation finish. |
| During policy restoration | Partially enabled tasks remain launcher-blocked. Resume exit with matching ID/completion declaration; enter refuses restoring state. |
| After atomic release, before health closure | Completion and exact policy were verified before release. Status/recover reports pending archive; resume `exit --execute --session-id ID --db-operation-complete`. New enter cannot hide it. |
| Missing/corrupt/mismatched active metadata | Keep blocked; refuse mutation. Reconstruct only from trusted policy evidence; never guess all tasks should be enabled or delete marker to restart. |
| State older than 24 hours | Keep blocked; inspect DB work. Matching ID plus `--acknowledge-stale` permits explicit recovery/revalidation or exit. |
| Corrupt archive | Report recovery required; refuse new maintenance until manually reviewed. |

`recover` without execute is inspection only; execute resumes enter. Interrupted
restore/release resumes through `exit`. No command blindly deletes state,
recreates lost policy, or restarts after an uncertain crash. Ordinary tool death
and reboot retain state; storage corruption, manual deletion, or hardware failure
requires operator review. Retain session evidence in the operational record.

## Ambiguous process identities

V1 treated every unknown descendant as dangerous. Read-only inspection confirmed
System32 `conhost.exe` descendants with exact console-host argv. V2 excludes only
those verified infrastructure processes from ambiguity; it grants them no kill
rights. Spoofed paths, missing identities, unexpected arguments, and unknown
descendants below a console host still block and protect project trees from
cleanup. Project paths now give hints even if the root has another name. The
snapshot helper recognizes its root argument without becoming ambiguous itself.

Complex/unreadable editor and automation shells remain blockers. Parent name
alone never proves unrelatedness. Historical counts such as 14 vary with active
editors/tools; compare classifiers on the same snapshot. No ambiguity becomes
termination permission.

## Structured output and exit codes

Retain V1's `tasks`, `workers`, `duplicates`, `stale_processes`, `warnings`,
`database`, `quiesced`, `maintenance_status`, and `safe_for_maintenance`.
Session commands add `maintenance_session`, `barrier_active`, `restart_blocked`,
`task_policy_snapshot`, `task_states`, `worker_trees`, `stale_workers`,
`safe_for_db_maintenance`, `maintenance_blockers`, `recovery_required`,
`stale_session`, `pending_exit_journals`, `unknown_restart_tasks`,
`installation_verified`, `inspection_errors`, and `safety_scope`.
`safe_for_maintenance` aliases the strict new DB contract for session commands.
No raw commands, task arguments, or secrets are emitted/stored; action identity
is hashed. Metadata contains tool/version, UUID, timestamps, root, DB path and
fingerprint, policy, phase/completion, and exit/start progress.

| Code | Meaning |
| --- | --- |
| 0 | SAFE maintenance verification; successful enter/exit; valid dry-run; healthy ordinary runtime status. |
| 1 | Refusal, failed inspection/mutation, blocked enter, unverified restore, unhealthy runtime status. |
| 2 | NOT SAFE maintenance verification/recover inspection; legacy stop achieved observed quiescence; argparse usage error. |

Legacy `stop`/`start` keep V1 semantics; stop never authorizes DB work. Legacy
`start --execute` refuses an active/corrupt barrier. Use sessions for future DB
maintenance. `--skip-database` supports read-only machine inspection, cannot prove
SAFE, and cannot release an active session without DB readability.

## Future integration and production operation order

1. Review/integrate Operations V1 first, then `ops/maintenance-barrier` on top.
2. In a separately authorized operational-code deployment, install the shared
   gate helper before all three guarded launchers; install matching session/tool
   and task helper. Preserve `.maintenance` and `.env`. This bootstrap changes
   no DB state or task definitions and never enables Daily Top Picks. Verify the
   complete installation before relying on it.
3. Run status → enter dry-run → authorized enter execute.
4. Inspect survivors; authorize conservative recovery if needed. Run
   `verify --maintenance`; require exit 0 and SAFE JSON.
5. Take a SQLite-aware backup and verify it.
6. Perform the separately authorized deployment/SQL/backfill/migration with its
   appropriate connection guard, retaining the barrier. Reverify after long
   pauses and before each new DB operation.
7. Run exit dry-run with session ID.
8. Once DB work finishes, execute exit with ID and completion declaration.
9. Verify runtime task policy/trees, then application-specific runtime health
   through suitable read-only diagnostics. Other business branches follow this
   workflow after the safety layer is integrated; review their dependencies
   separately rather than assuming an integration order between them.

This replaces ad-hoc process-tree deployment handling after installing the
guarded launchers/tooling and passing the actual machine's readiness gate.
Development validation is not production SAFE or authorization to deploy.

## Development validation

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/test_maintenance.py tests/test_maintenance_session.py tests/test_windows_launcher.py
.\.venv\Scripts\python.exe -m ruff check .
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m pip check
git diff --check
```

Parse every PowerShell script for syntax. Synthetic runtime tests execute all
three launchers with temporary barriers/sentinel interpreters, check the
cross-language mutex, and run the real backend/helper with fake task/process
cmdlets. No real scheduler mutation, production process termination, message
delivery, or production SQLite opening is needed.
