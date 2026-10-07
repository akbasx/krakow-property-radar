# Safe headless production remediation

This is an offline, two-stage operator workflow. Planning reads production SQLite;
execution is a separately authorized maintenance operation. Developing, testing,
merging or installing this tool does **not** authorize running it against production.

## Why standalone Command Prompt

VS Code integrated PowerShell shells remain ambiguous because their startup argv
cannot prove what they may execute later. Their Code.exe parent does not establish
writer ownership. The existing classifier, PID checks, launcher hashes and strict
`SAFE FOR DB MAINTENANCE` contract are unchanged.

The `.cmd` launcher invokes the production virtualenv Python directly. Orchestration
calls the existing maintenance session/backend **in the same Python process**.
The classifier's existing inspection-process exemption therefore covers only the
observer and its identical-command venv redirector chain. Launching maintenance
in a separate Python subprocess would leave the runner classified as a possible
manual project writer. No PowerShell operator shell, PID allowlist, parent-process
exemption or automatic editor/shell/worker termination is introduced. The existing
maintenance backend still uses its short-lived, recognized PowerShell snapshot and
task helpers internally.

Access/compliance: existing user-saved local OLX files and persisted email-derived
row facts only. No marketplace API, website, redirects, CAPTCHA, Gmail, scraping,
network fetch, login or extraction adapter is invoked. No new real source is added.

## Integration and deployment, separately authorized

1. Review `ops/headless-remediation-runner`, especially crash/stop tests. Integrate
   it into main using the normal repository review workflow and push main.
2. Install that reviewed main revision into production using the existing deployment
   maintenance procedure. Preserve `.env`, `.maintenance`, virtualenv, logs and data.
   There are no schema changes, new dependencies, task definition changes or guarded
   launcher replacements in this branch. Do not merge/deploy by running this runner.
3. Validate clean production main equals origin/main and the guarded installation
   through read-only maintenance status. Run the new runner's `--help`.
4. Generate a **new** plan after deployment. Old plans bind the previous production
   and tool revisions and must not be reused. The branch/worktree runner cannot
   execute production: the executing code root must equal the protected root.

## Simple future live operator procedure

These commands are examples for **after deployment and authorization**, not actions
performed during development. Use a new absolute audit directory each time. `RUN`
below is a placeholder you replace with a fresh UTC timestamp, such as the output
of `[DateTime]::UtcNow.ToString('yyyyMMddTHHmmssZ')` while preparing the plan.

**Step 1, while VS Code is open:** generate and review the plan. This writes audit
artifacts only; SQLite is `mode=ro` and `query_only=ON` in one read transaction.
It performs full integrity/FK checks but never enters maintenance or initializes
schema. It accepts an explicit absolute DB path, bound to the maintenance root's
`data/property_radar.db`. SQLite may manage its read-side WAL/SHM infrastructure;
no application data mutation is made. Audit directories must be outside production.

```cmd
"D:\Projects\krakow-property-radar\main\.venv\Scripts\python.exe" "D:\Projects\krakow-property-radar\main\scripts\headless_remediation.py" plan --production-root "D:\Projects\krakow-property-radar\main" --database "D:\Projects\krakow-property-radar\main\data\property_radar.db" --audit-dir "D:\Projects\krakow-property-radar\data-remediation-audit\RUN" --olx-evidence "D:\Projects\krakow-property-radar\main\data\manual_inventory\olx\olx_mieszkania_01.html"
```

Supply the actual existing saved file containing OLX 1122's exact identity/card.
Repeat `--olx-evidence "ABSOLUTE-FILE"` for additional local files if needed. File
names above are examples, not a claim that the target card is in that file. Missing
or conflicting evidence never becomes APPLY. Do not download anything to satisfy
the plan. Inspect `manifest.json` and `report.md`: all proposed values, dispositions,
identities, evidence types/hashes and manual state are present. This is the operator's
review point. Do not edit the JSON to authorize different operations; regenerate.

**Step 2:** close **all** VS Code windows. Also close other unreviewed interactive
project writer shells. Do not manipulate PIDs or Task Scheduler manually.

**Step 3:** open a normal standalone Windows Command Prompt.

**Step 4:** run this **one command**, replacing RUN with the reviewed audit directory:

```cmd
"D:\Projects\krakow-property-radar\main\scripts\run-remediation-headless.cmd" "D:\Projects\krakow-property-radar\data-remediation-audit\RUN\manifest.json" --execute
```

Omit `--execute` for a read-only preview. Default preview creates no runner state,
barrier, task, process or DB mutation and does not acquire maintenance gates. It
still reports live process ambiguity. The launcher accepts only a manifest and the
optional literal `--execute`, preserves Python's exit code, resolves production
from its own installed directory and works from any current directory.

**Step 5:** wait for `COMPLETE` or a nonzero safe-stop result. The console prints
the audit directory and each durable phase. Do not close the terminal while work
is in progress. An interrupted run is recoverable as described below.

**Step 6:** reopen VS Code and inspect `report.md`, `state.json` and the referenced
JSON evidence. Reopening VS Code during maintenance can introduce blockers; it
does not authorize clearing the barrier.

## Commands

Use the production Python and script absolute paths shown above for each command:

```cmd
headless_remediation.py status --manifest "ABSOLUTE-AUDIT\manifest.json"
headless_remediation.py report --manifest "ABSOLUTE-AUDIT\manifest.json"
headless_remediation.py execute --manifest "ABSOLUTE-AUDIT\manifest.json"
headless_remediation.py execute --manifest "ABSOLUTE-AUDIT\manifest.json" --execute
headless_remediation.py resume --manifest "ABSOLUTE-AUDIT\manifest.json" --execute
```

`status` reads runner and real maintenance state, backup existence and session
policy without updating artifacts. `report` regenerates only the Markdown audit
report. Neither accepts `--execute`. `resume` without `--execute` is a preview.
The CLI defaults its root to the installed script root; an explicit conflicting
`--production-root` refuses. Development plans may use an explicit production root
for read-only analysis, but must be regenerated with deployed tools before live use.

## Scope, evidence and integrity

- OLX DB 1122: 7150 to 884000 only, with sale type, exact source identity, URL/title
  agreement and current local OLX parser agreement. Already 884000 is
  ALREADY_CORRECT; another value or identity is SKIP_CHANGED. No source observation,
  PRICE_DROP event or price history is created by this correction.
- Otodom DB 1205/1294: `new` to `developer_standard` only, using direct persisted
  row wording and current condition classifier agreement. Generic new-build wording
  does not suffice. Already developer_standard is ALREADY_CORRECT.
- City: fresh binary-exact `Krakow` to `Kraków` candidates only. No fuzzy geography.
  Newly appearing alias rows after review are not silently added to APPLY: generate
  another plan to review them. Candidate count is never assumed to be eleven/eight.
- Streets/location: DEFER_NO_EVIDENCE; zero updates. This version deliberately has
  no arbitrary street-entry ingestion path or projected historical blanket updates.
- Any manual enrichment record on the candidate or existing cluster blocks the
  candidate conservatively, even if its apparent fields are unrelated. Representative
  selection is not guessed; manual state is hashed and checked again under freeze.

The manifest includes UTC generation time, production root/DB/schema/identity
fingerprint, full logical baseline, repository/tool revision and code hash, profile
hash, dispositions, per-APPLY identity/field/old/new/evidence/confidence/manual state.
Canonical JSON uses sorted keys, ASCII escapes, fixed separators and disallows NaN.
SHA-256 covers the canonical payload. A separate sealed plan receipt and sealed
runner state anchor the manifest hash. Duplicate JSON keys refuse. Execution
artifacts are sealed and their digests are referenced from atomic runner state.
Paths must be absolute and free from junction/symlink redirection.

These hashes detect accidental edits, stale/mismatched files and partial metadata.
They are **not authentication against a malicious local administrator** who can
rewrite all artifacts and code. Protect the local root/audit permissions. Backups
contain production information; retain them outside Git with normal private local
access. Reports never print credentials, raw process/task argv, buyer IDs or notes.
No `.env`, backup, DB or production snapshot belongs in commits.

New executions require a plan at most 24 hours old, unchanged clean production
main/origin-main revision, exact tool identity, profile and schema. Resume after
freeze does not expire a valid plan simply due to elapsed time, but stale maintenance
sessions require the existing explicitly reviewed recovery procedure. Source facts,
manual state and current evidence are re-read; changed candidates are skipped.

## Durable state machine and maintenance

Normal completed phases:

```text
PREFLIGHT -> PLAN_VALIDATED -> ENTER_PENDING -> MAINTENANCE_ENTERED
-> SAFE_VERIFIED -> BACKUP_VERIFIED -> FROZEN_MANIFEST_VERIFIED
-> REHEARSAL_PASSED -> TRANSACTION_PENDING -> CORRECTIONS_APPLIED
-> POST_AUDIT_PASSED -> EXIT_PENDING -> EXIT_COMPLETED
-> HEALTH_VERIFIED -> COMPLETE
```

Sealed state is flushed and atomically replaced before/after relevant mutations.
`completed_phase` records the last durable proof; `phase` may report SAFE_STOP or
POST_WRITE_ATTENTION_REQUIRED without discarding that recovery position. A root
control mutex serializes the complete execute/resume workflow with other runners
and existing maintenance commands. It is the existing Windows maintenance control
mutex; same-thread recursive acquisition is intentional. It is not a second restart
barrier. Read-only commands do not acquire it.

Fresh status, entry dry-run and live task/process assumptions are checked before
entry. Any ambiguity prints:

```text
HEADLESS EXECUTION BLOCKED: Close VS Code completely and retry from standalone Command Prompt.
```

No process is killed. The unchanged classifier is also rerun immediately before
each delegated task mutation and on the entry observations before publication,
including the existing session tool's serialized reinspection. A newly observed
blocker between planning/entry dry-run and execute is refused before publication.
Entry/exit/recovery use the existing session API,
installed guards, task action validation, named startup gate, original policy and
strict SAFE verification. Daily Top Picks must be disabled with no worker. Shared
Buyer must have no activation receipts/decisions or configured shared-mode request.
An additional conservative runner check also refuses any observed Code.exe process,
even without an integrated terminal. This strengthens the outside-editor workflow;
it changes no classifier result or exemption and grants no termination rights.

ENTER_PENDING is written before publication. A backend hook reads the just-published
session and records its exact ID **before the first task mutation**, and the entry
result records it again immediately. If a crash falls into the smaller publication
to hook interval, the barrier stays protective; an unknown session is never adopted
automatically. That case requires operator review using existing maintenance status
and recovery, rather than guessing ownership. A second execute never creates a
session for an operation already past PREFLIGHT: use resume.

Graceful task stop can leave Python children. This runner never authorizes forced
cleanup. It stops with the captured session ID and barrier. Separately review any
survivors under the existing maintenance runbook's identity-pinned recovery policy;
do not kill an ambiguous process. Resume only after the maintenance tool proves SAFE.

## Backup, frozen rehearsal and transaction

After SAFE, SQLite's online backup API includes committed WAL data. Backup verification
checks SHA-256, integrity/FK, schema, every table count/hash, listing row hashes, source
counts and identities. The live frozen DB must equal the verified backup logically.
No active-WAL main-file copy is used. A partial/unrecorded backup is never reused or
overwritten by guessing. A recorded backup is reverified on resume.
The destination is finalized in DELETE journal mode and explicitly closed before
hashing, so its hash does not depend on a later connection close or WAL sidecar.
Source journal mode is unchanged. Backup retries have a 60-second deadline; a
timeout retains the unverified copy for review and keeps maintenance protective.

Every proposed APPLY is re-read from frozen production, including row identity,
old value, local evidence and manual state. Changed candidates move to SKIP_CHANGED
or another appropriate deferral; the sealed final manifest persists the exact final
set. A fresh SQLite-aware copy of the frozen backup rehearses that final set using
the **same** engine as production. Table-level fingerprints and exhaustive listing
field diffs prove authorized changes only. Rehearsal JSON records the exact expected
post-state; this is also the commit-recovery fingerprint.

Production uses mode=rw (never silently creates a missing DB), foreign keys ON,
`BEGIN IMMEDIATE`, zero busy timeout, explicit IDs/source identities/allowlisted
fields, expected-old-value predicates and exact rowcount=1 assertions. Any failed
guard or side effect rolls back **all** updates. The frozen baseline is rechecked
inside that transaction. Full integrity/FK and every table/listing-field audit happen
**before COMMIT**, and the result must exactly equal rehearsal. A second full
post-write audit happens while the barrier remains active.

No identity keys, alias/cluster records, listing insert/delete, history, NEW,
PRICE_DROP, outbox, recommendations, buyer state or notification delivery may change
in the frozen correction window. Unexpected SQLite triggers fail the audit and
roll back before commit. There is no notification client, ingestion/upsert, migration,
bootstrap, recommendation-delivery command or network access in the correction path.

## Derived scores

Only records with corrected price/condition receive their six opportunity metadata fields
refreshed, using the current HardFilterEngine/OpportunityScorer and repository's
existing no-event score storage semantics. No scoring weights/thresholds change.
Values and old-value guards for these fields are recorded in the final manifest
before rehearsal; they are applied within the same transaction rather than invoking
the broad rescore utility or its schema bootstrap. Manual candidates are conservatively
blocked, including cluster manual facts. Existing BuyerAssessmentService calculates
a diagnostic ranking score without market context; it is labeled as such. Full
inventory ranks and market-relative ranking are not fabricated or broadly rebuilt.
They remain report-time calculations through the existing recommendation services.
Delivered recommendation history is never rewritten.
Exact city aliases already have equivalent locality meaning in the existing scoring
services, so alias-only corrections do not refresh scores or timestamps. Cluster and
identity state is preserved, with its full table fingerprints verified unchanged.

## Stops, crashes and resume

Use this from standalone Command Prompt, with the exact audit manifest:

```cmd
"D:\Projects\krakow-property-radar\main\.venv\Scripts\python.exe" "D:\Projects\krakow-property-radar\main\scripts\headless_remediation.py" resume --manifest "D:\Projects\krakow-property-radar\data-remediation-audit\RUN\manifest.json" --execute
```

Resume verifies sealed state/artifacts, real task/process/session identities,
backup hash/logical state and transaction evidence. It never blindly reruns all
steps, deletes a barrier or restores a whole DB file.

| Interruption | Behavior |
| --- | --- |
| Before entry | No production changes; fresh plan/review needed if expired or revised. |
| After entry | Existing barrier remains; resume/recover exact recorded session and require SAFE. |
| Publication before ID hook | Stop; unknown session ownership requires reviewed maintenance recovery. |
| Partial/unrecorded backup | Stop; retain it for review. Never overwrite/reuse it as verified. |
| Verified backup/final rehearsal | Verify recorded artifacts and continue first unproved step. |
| Inside correction transaction | SQLite rollback on connection close/process death; inspect current fingerprint. |
| COMMIT before state update | TRANSACTION_PENDING persists; compare full current DB with frozen baseline and rehearsed post-state. Exact baseline permits guarded retry; a distinct exact post-state proves committed changes. If the baseline and post-state are identical, commit the guarded empty transaction instead of guessing. Anything else stops. |
| Committed but post-audit failure | POST_WRITE_ATTENTION_REQUIRED, retain active barrier; DO NOT restart production. Resume can audit again only from exact evidence. No automatic file restore. |
| Interrupted exit | Follow existing active/restoring/released/archive journal; verify completed audit, exact ID, backup and frozen post-state before continuing active exit. |
| After release/health failure | Barrier has already been released; report runtime attention accurately. Do not pretend production is still frozen or automatically kill/refreeze tasks. Review status and resume health/exit journal as applicable. |

Unknown/corrupt/mismatched sessions, changed artifacts/code/schema, stale session,
unexpected DB fingerprints or new ambiguity stop with guidance. Correct such cases
only through reviewed existing maintenance recovery; never rename/delete `.maintenance`
or manually start tasks to bypass protection.

## Exit and runtime health limits

After successful audits, exit dry-run and exit execute receive the exact session ID
and DB-operation-complete declaration. The existing maintenance API restores each
captured enabled bit, starts only permitted previously running Radar/Control tasks,
releases/archive-closes the barrier, verifies worker trees and handles interrupted
restart journals. Daily Top Picks is neither enabled nor started.

Four runtime observations across 60 seconds check restored task policy/tree identities,
closed barrier/session, corrected facts, inactive Shared Buyer, unchanged Top Picks
log, and newly appended error/DB-lock/maintenance/V2/migration log markers. Unexpected
log rotation/unreadability or excessive log output refuses a health conclusion.
Delivered growth over 20 during observation is treated as attention, not silently
accepted. Health JSON separates live monitoring counts from the frozen remediation
audit; normal marketplace monitoring may update listings/history/outbox after release.

This bounded observation catches observed failures; it is not a proof of future
availability or a Telegram server audit. No V2 command is invoked by the runner.
It cannot establish the absence of an unlogged external Telegram sender. The
no-remediation-alert proof is the unchanged frozen notification/history state plus
the absence of any send API in this workflow. It is **not** a promise that normal
monitoring stops sending its authorized alerts after restart.

## Validation

Tests use only synthetic tasks/processes and temporary SQLite DBs, including the
real maintenance session logic through a fake backend and safe fake launcher target.
No production scheduler/process/DB mutation or Telegram activity is required.

```cmd
python -m pytest -q tests/test_headless_remediation.py tests/test_maintenance.py tests/test_maintenance_session.py tests/test_windows_launcher.py
python -m ruff check .
python -m pytest -q
git diff --check
python -m pip check
```

This runner is designed to replace the repeated interactive remediation attempts
after review/integration/deployment. Synthetic validation does not itself mean live
SAFE; the real headless execution must still pass every existing maintenance blocker.
