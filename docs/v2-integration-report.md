# Fresh V2 integration — 2026-10-05

Integration is prepared for a separately authorized, controlled **legacy-mode code
deployment**, subject to the production maintenance gates below. It is **not** a
Telegram V2 launch approval or evidence that the live machine is SAFE for DB work.
No rollout was performed.

## Provenance and isolation

- Worktree: `D:\Projects\krakow-property-radar\worktrees\integration-v2`.
- Branch: `integration/v2-prelaunch`.
- Base: current fetched `origin/main`,
  `2a85b9b63232f6875dc541686cc095e5ee045404`. No base advancement was encountered.
- Production main and all seven relevant completed/audit worktrees were clean.
  All supplied origin tips matched exactly. No historical integration branch was
  merged again; its deployed history is already in the main base.
- A fresh local `.venv` was created with documented editable `.[dev]` dependencies:
  Python 3.14.7, pip 26.2.1, pytest 9.1.1, Ruff 0.16.10.
- No production `.env`, credentials, runtime state, SQLite database, or snapshot
  was copied or opened. Databases used by tests/benchmarks were temporary synthetic
  files. Ignored `.cache` contains synthetic benchmark output and one diagnostic;
  none is committed as raw evidence.

| Integrated remote branch | Verified tip | Integration merge |
| --- | --- | --- |
| `perf/duplicate-clustering` | `66f7a5960dd441ee430a000c0f1feea29ea78ba7` | `ee91b7adb3fd23bc9f5135191e054c1c59835166` |
| `perf/buyer-ranking` | `8203d247c9649847a181b557abd2b6ffeb18ad2d` | `d398e33ad7db2db7e74dee45870c74bc1e983b92` |
| `fix/data-quality-correctness` | `f1fff97190d45a6fbc1175824c72900616e594e5` | `7c72cc971f96c530b14c1121c89723648fb149a1` |
| `ops/maintenance-barrier` | `f45ac3dd3ea08b05278229c56ee0b08f8a26808c` | `e763f6689d657f5c664e34a5aa472f33df061db3` |
| `plan/telegram-v2-launch` | `0ecf3d29d7e888d0c330c8ad1beb3a468892c05e` | `06c91b7cf11b4c299e2ae0d357e4fa36e7a79871` |

The correctness branch includes audit commit
`60653f63376a5c1059608ccfe1eb537c759086b8`. The barrier branch includes Operations
V1 commit `51229494189a3cbe93095844288d3185abff6bce`; no separate V1 merge was
needed. All merges preserve both parents; there was no squash or rebase.

## Semantic conflict resolution and integration-only changes

Only `app/recommendations/service.py` conflicted, during the Telegram V2 merge:
the import block and candidate assessment overlapped with batched enrichment.
The resolution retains `func`/latest-delivery batching, snapshot market caching,
optimized POSSIBLE review, and V2 validation/shared assessment interfaces.

Both ordinary ranking and launch assessment now call one `_assess_record`, using
the existing filter, opportunity scorer, buyer assessor and ranking key. Manual
facts load once per run. Ordinary ranking overlays each raw representative's own
manual facts. Launch assesses every source row and resolves each cluster's raw
canonical manual owner in a batch, reusing the representative helper. This
preserves the original V2 `effective_listing` behavior for nonrepresentatives,
including POSSIBLE memberships; it does not merge conflicting overlays.
Invalid canonical resolution retains every affected member's exclusion instead
of choosing another owner. The preview's confirmed-only presentation dedup policy
remains separate from that existing manual-fact ownership policy.

Five integration cases were added to `tests/test_telegram_v2_launch.py`: three
membership variants compare every candidate field against the pinned V2 service
and enforce bounded read queries; one preserves invalid-cluster exclusions; one
feeds corrected price/condition/city/street facts through optimized assignment,
historical-equivalent ranking and read-only confirmed-deduplicated preview.
This report is the only other integration-only artifact. No thresholds were
weakened and no tests were removed.

## Correctness and compatibility results

- Cluster oracle: exact assignments, cluster IDs/memberships, match types/scores,
  evidence, legacy/unclustered behavior and review pairs pass.
- Ranking oracle: exact scores, order/top-N, confidence, full raw/sensitivity
  market context, medians, enrichment, presentation and import summaries pass.
  Snapshot caching preserves cohort membership; no scoring/duplicate thresholds,
  filter weights or market-cohort rules changed.
- Data correctness: explicit OLX sale price wins; monthly/payment values cannot
  substitute for it; the sanitized failure pattern yields **884,000 PLN**.
  Developer finish overrides inappropriate legacy NEW rewards, while new-build
  wording alone does not imply ready condition. Source-bounded streets, valid
  streets and Krakow/Kraków normalization pass. Otodom identity-generation and
  repository/alias code are unchanged; the deferred 16-token migration is inactive.
- V2: deterministic SELECT-only preview; existing SQLite opened with `mode=ro`
  and `query_only`; no migrations/writes, credentials, Telegram API, external
  translation or network calls. Zero/fewer-than-20/exactly-20/>20 cases pass;
  limit remains at most 20. EXACT/PROBABLE presentation dedup, POSSIBLE retention,
  score-first order, hard/legacy rejects, manual facts and market evidence pass.
- Operations V2: synthetic tests cover real guarded launcher scripts, active and
  corrupt barrier refusal, startup mutex race, dry-run defaults, explicit execute,
  session IDs, original policy restoration, ambiguous processes, crash/recovery,
  JSON compatibility and SAFE contract. Fake Windows cmdlets/backends are used;
  real production tasks/processes are never controlled by these tests.
- Legacy: `TELEGRAM_ALLOWED_USER_ID` starts without Shared Buyer migration;
  multi-buyer writes stay explicitly migration-gated. No automatic V2/Top-20 send
  exists. No-session startup is unblocked and creates no maintenance state.
- Bootstrap: temporary fresh databases and additive legacy upgrades pass, including
  buyer tables without activation, idempotent initialization, Domiporta/other
  backfill, scoring/recommendations, preview and the read-only data-quality audit.

## Combined optimized benchmarks

Each measurement used one warmed optimized run, with no concurrent pytest or other
benchmark workload from this task. No expensive historical OLD baseline was rerun.
All persisted historical comparisons below come from the integrated branch reports;
they are not fresh paired speed measurements or production latency guarantees.

| Existing rows | Assignment batch | Assignment phase (s) | Ranking phase (s) | Ranking incl. result detachment (s) | Ranking harness import, 30 inputs (s) | Clustering harness full import (s) |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 500 | 50 | 1.013 | 0.385 | 0.454 | 0.909 | 3.436 |
| 1,000 | 50 | 1.082 | 0.954 | 1.117 | 1.270 | 4.672 |
| 4,300 | 200 | 6.572 | 8.127 | 8.747 | 8.693 | 24.141 |

The ranking import harness uses `--batch 20`: 20 existing inputs, five new inputs
and five hard rejects. The clustering full-import batch is 50/50/200 new inputs,
half existing-property counterparts and half new properties. These are different
fixtures and their absolute import times must not be compared with one another.

At 4,300 rows, historical assignment was 1,016.729 s; ranking 690.634 s; the
ranking import workflow 217.276 s; and the 200-row full import 1,335.974 s.
Both algorithmic reductions remain: assignment uses **1,200 SQL statements and
2,334 comparisons** for 200 assignments, versus historical 871,100/879,900;
ranking uses **10 SQL statements and 16 statistics computations**, versus
historical 17,898/4,696. Ranking still returns 2,177 candidates from 2,348
assessments. The full combined import creates 200 rows, accepts all 200, ends
with 4,500 memberships/4,400 clusters and retains its expected summary counts.

The 4,300-row cluster digest matches the documented historical result:
`579411d6924027b2601fa22bc002f101a7e501b4322a09995f060b359ebad4b4`.
The ranking import summary also matches:
`a620115417b17d6762bf82c6a0130c48c6aafd5b2f26c868439fee00b3e1fb74`.
Integrated ranking digest:
`565eb188df21883e01b485bed25211355e59bcc8ab34d1aad1c7549b0584f064`.
Its difference from the ranking branch's documented digest is intentional city
normalization. A disposable 4,300-row diagnostic overriding only that city
validator in generation/conversion reproduced the exact original digest:
`108afc652e1853f63cded480eb6e5bc75b309534c086211c87d676dcf68e2ef3`.
Production code retained normalization throughout; the diagnostic was uncommitted.

Reproduction commands (all in the integration worktree):

```powershell
.\.venv\Scripts\python.exe -m benchmarks.duplicate_clustering --sizes 500 1000 --inserted 50 --repeat 1
.\.venv\Scripts\python.exe -m benchmarks.duplicate_clustering --sizes 4300 --inserted 200 --repeat 1
.\.venv\Scripts\python.exe -m benchmarks.buyer_ranking --sizes 500 1000 4300 --repeat 1 --output .cache/v2-ranking.json
.\.venv\Scripts\python.exe -m benchmarks.buyer_ranking --mode import --batch 20 --sizes 500 1000 4300 --repeat 1 --output .cache/v2-import.json
.\.venv\Scripts\python.exe -m benchmarks.duplicate_clustering --mode import --sizes 500 1000 --inserted 50 --repeat 1
.\.venv\Scripts\python.exe -m benchmarks.duplicate_clustering --mode import --sizes 4300 --inserted 200 --repeat 1
```

## Final validation and review

- Targeted: **480 passed in 266.23 s**, covering clustering/ranking equivalence,
  correctness/audit, V2, operations/launchers, bootstrap, Shared Buyer, Telegram,
  Domiporta and manual backfill.
- Added integration cases: **5 passed in 11.08 s**.
- Existing feature integration: **10 passed in 15.48 s**.
- Full pytest: **1,305 passed in 327.39 s (5:27)**, with no failures or skips.
- Ruff: passed. `pip check`: no broken requirements.
- Windows PowerShell parser: all seven repository `.ps1` scripts, zero errors.
- Working/staged/combined diff whitespace checks: passed.
- Review: no changes to scoring/filter thresholds, identity-generation/repository
  code, schema/bootstrap code, Telegram settings, or task installation definitions.
  No newly tracked DBs, audit snapshots, backups, `.env`, real HTML, profiles,
  benchmark output or credential-shaped tokens. Maintenance retains verified
  process-identity checks; no broad Python kill was introduced.
- Production main, SQLite, tasks/processes and configuration untouched. No real
  Telegram send/delete, production correction, Shared Buyer activation/migration,
  V2 launch or Daily Top Picks enablement. Live configuration/task state was not
  independently re-inspected; compatibility/protection conclusions use code and
  synthetic tests, not credentials or a live scheduler mutation.
- Publication target: only `integration/v2-prelaunch`, with upstream tracking.
  The final handoff records the pushed integration-only tests/report commit and
  remote-tip/clean-status verification. Production main is neither merged nor
  pushed by this task.

## Deferred work and exact recommended rollout sequence

The upstream correctness report identifies future guarded corrections: the OLX
price defect, two condition rows, eight city aliases and individually evidenced
streets. These candidates require a fresh snapshot and old-value checks; no
production counts were revalidated here. The 16 Otodom token aliases remain a
separate continuity-preserving migration. Enrichment remains for unknown parking,
years/conditions, ownership/TBS, atypical dimensions, contradictory floors,
planned delivery, estate-city/street/geography evidence and URL verification.
Buyer scoring calibration and V2 business-rule acceptance remain separate work;
this integration changes neither weights nor launch approval.

1. Review this branch/report and authorize a **legacy-mode code rollout**. Record
   the exact integration revision and verify production main/configuration and
   Daily Top Picks disabled policy. Revalidate against any later main changes.
2. Bootstrap the operations safety layer from this revision: gate helper first,
   matching maintenance Python/Windows helpers, then all three guarded launchers.
   Preserve `.env`, `.maintenance`, task definitions and original enabled policy.
   Verify complete installation before relying on a maintenance session.
3. Run production maintenance `status`, then `enter --dry-run`. Review blockers
   and original policy. Under that rollout authorization, use `enter --execute`,
   record its session ID, and inspect survivors. Do not assume unknown processes
   are safe or authorize termination automatically.
4. Require `verify --maintenance` exit 0 and SAFE JSON: durable matching barrier,
   disabled tasks, no known/ambiguous writers or unexpected restart paths, and
   readable expected DB. Take and verify a SQLite-aware backup and rollback plan.
5. Deploy the exact tested application revision with the barrier retained; verify
   Python/dependencies and legacy single-user settings. No Shared Buyer migration,
   history reset, inventory re-import, task enablement or V2 send accompanies this.
6. If fact corrections are separately authorized, prepare an identity-keyed manifest
   from a fresh consistent snapshot; test expected-old-value transaction and
   current-weight rescoring on a disposable copy first. Preserve IDs, aliases,
   history/FKs, buyer workflow and verified facts. Apply only approved rows and
   record factual corrections separately from market price movements, with no
   correction-triggered Telegram events. Otherwise defer all row corrections.
7. While blocked, verify integrity/FKs, schema compatibility, identity continuity,
   targeted facts, read-only audit/ranking, and pending notification safety. Run
   an explicit-database V2 preview only as a review artifact if desired; review
   its warnings without delivery. Reverify SAFE before additional DB work.
8. Run `exit --dry-run --session-id ID --db-operation-complete`; review the exact
   restoration plan. Once checks pass, execute exit with the same ID/completion
   declaration. Restore only captured policy/running tasks; Daily Top Picks stays
   disabled. Verify runtime health and monitor first legacy runs for regressions.
9. Perform targeted enrichment, guarded alias migration and scoring calibration
   only in their own approved work. For a later V2 launch, first implement/test
   the dedicated generation ledger/sender and uncertain-send recovery, approve
   final criteria/representatives/pending-intent disposition, then follow the
   complete [V2 runbook](telegram_v2_launch_readiness.md): final safe snapshot,
   reviewed frozen at-most-20 manifest, user-approved manual chat cleanup,
   controlled ledger-backed delivery, verification and authorized worker resume.
   Existing `top_picks --send` is not a V2 launcher. Shared Buyer activation and
   Daily Top Picks remain separately gated.

These steps are recommendations for a later authorized task. None was executed.
