# Duplicate assignment performance

Base: `2a85b9b63232f6875dc541686cc095e5ee045404` (`origin/main`, fetched before work).

## Scope and access

Development uses the isolated `perf/duplicate-clustering` worktree. Measurements
use generated models and disposable SQLite files, never production data, backups,
credentials, real saved HTML, listing websites, workers, or Scheduled Tasks.
No source adapter, threshold, identity rule, notification or delivery code changes.

## Original execution path

1. Manual backfill parsers read local supplied files, independently per source.
   `parse_manual_backfill` removes repeated identities across cards/pages; the CLI
   passes those seeds to `InventoryService.import_seeds`.
2. Each accepted seed is upserted in its own repository transaction. The canonical
   listing is reloaded (including aliases and `preserve_existing`), filtered and
   opportunity-scored, and its score is saved in another transaction.
3. `ClusterService.assign_listing` is called once per accepted seed, with its own
   transaction. Monitoring uses this same assignment entry point. Existing
   membership returns immediately, even if the observation changed its fields.
4. For an unassigned listing, the original implementation loads every cluster ID,
   then issues one member query per cluster. Every member is converted back into a
   Pydantic listing and compared, including normalization of city, street, district,
   and title. A candidate must match **every** member. Exactly one candidate is
   joined; existing clusters are never merged. The highest-scoring assessment is
   persisted with its evidence, retaining first-member tie behavior.
5. Otherwise, another query loads every legacy unclustered listing. Exactly one
   match bootstraps a pair only when there were no candidate clusters. Ambiguity
   creates a singleton. New clusters require one flush to obtain their ID; member
   rows are flushed at transaction completion. There is no commit per comparison.
6. After the seed loop, read-only buyer ranking recalculates market context and
   recommendation classes. Possible-duplicate discovery runs separately for that
   presentation and for the imported-seed summary; these never create memberships.

With N mostly singleton existing clusters and M new listings, assignment made
O(MN + M²) member queries, conversions and comparisons; a fresh inventory therefore
has quadratic growth. The schema already has a unique source identity index,
unique listing membership index, and membership indexes on cluster/listing IDs.
The N+1 pattern persisted despite those indexes.

## Profile before implementation

Unchanged implementation, 500 existing singleton listings plus 50 new records:
95.48 seconds total; 94.32 seconds in assignment; 26,525 assignment SQL statements;
26,225 comparisons. cProfile attributed 43.38 cumulative seconds to SQLAlchemy
`Session._execute_internal` and about 10 seconds to `compare_listings`.
This diagnostic used same-source lookalikes. The final benchmark additionally uses
cross-source counterparts. Profiled timings are diagnostic, not final speed ratios.

The first equivalent optimized diagnostic took 3.13 seconds total, 1.89 seconds in
assignment, 300 assignment statements and 55 comparisons, with the identical stored
result SHA-256. SQLite commits then dominated the profile (1.49 seconds).

## Optimization and semantic argument

The candidate query applies only existing mandatory matcher conditions: property
type, room count, and `abs(area difference) <= 0.5`. It uses subtraction exactly as
the matcher does, avoiding rounded/bucket boundary exclusions. An equality arm
preserves the existing model's accepted infinite-area behavior (`inf - inf` is NaN
in Python and does not trigger its area-conflict comparison).

Exact source identity is resolved first and is unique in the listing table.
Every other auto-cluster pair must satisfy those conditions. Thus any qualifying
cluster has at least one coarse-compatible member. One SQL query selects such
cluster IDs and retrieves **all** their members, including incompatible/stale ones.
The unchanged matcher still assesses every member, in the original cluster and
membership order. No price, normalized city, title, parking or condition heuristic
is used to exclude confirmed candidates. The legacy fallback uses the same hard
conditions. It retains the original ambiguity and bootstrapping decisions.

This eliminates per-cluster SQL calls and conversion/comparison of unrelated rows.
Assignment uses a constant number of statements (six in the benchmark); SQL
candidate scans remain O(N), and full comparisons depend on candidate density.
Worst-case dense inventories can still require O(MN) comparisons.

No schema/index change or dependency is needed. On synthetic SQLite, EXPLAIN showed
candidate member retrieval using `ix_property_cluster_members_cluster_id`, member
lookup using the unique listing membership index, listing/cluster primary keys,
and legacy exclusion using `ix_property_cluster_members_listing_id`. A narrow
listing scan remains; adding an index to an `abs(...)` expression was not justified
by the post-change profile and would add write/migration cost.

## Reproducible benchmark

Run from the performance worktree using its isolated Python:

```powershell
.\.venv\Scripts\python.exe -m benchmarks.duplicate_clustering --sizes 500 --inserted 50 --repeat 3 --reference-ref 2a85b9b63232f6875dc541686cc095e5ee045404 --output .cache/before.json
.\.venv\Scripts\python.exe -m benchmarks.duplicate_clustering --sizes 500 --inserted 50 --repeat 3 --output .cache/after.json
```

Use `--mode import` for the full `InventoryService` path, `--profile` for cProfile,
and `--progress` for long runs. The historical module is loaded from git, with the
same installed dependencies and database configuration. Each run initializes its
own temporary file database and prepopulates singleton clusters outside the timer.
An unreported disposable 10-row warm-up exercises mapper/query compilation.

Fixtures rotate all five requested sources, apartments/houses, three cities,
prices, areas, rooms, floors, years, and streets. Half the new rows are cross-source
counterparts of existing properties and half introduce new properties. All IDs
and URLs are synthetic (`example.invalid`). Full import uses fixed benchmark time
and default settings patched in memory, without loading `.env` or sending anything.

Timers separate upsert and assignment wall time, comparison time, SQL read/write
execution time, and initial opportunity scoring in import mode. SQL time excludes
row fetching/ORM conversion/commit time; cProfile covers those separately. Counts
include assignment statements (reads and writes), full comparisons, converted rows,
assignments, final memberships and clusters. Converted candidate rows equal
`converted_rows - assignments`; repeated complete-link members can be counted more
than once. Comparison counts in the final tables refer only to assignment.
The stored-result hash includes cluster IDs, membership IDs, match type, score and
evidence, excluding timestamps. Import summaries are also returned for comparison.
Raw JSON/profiling output stays in ignored `.cache`; temporary DBs are removed.

## Regression coverage

`tests/clustering_reference.py` freezes the original assignment method as a test
oracle. Six equivalence cases combine three insertion orders with/without legacy
unclustered rows. They check every assignment, flags, IDs, full stored evidence,
origins and possible-review pairs. Fixtures cover exact identities, aliases,
cross-source counterparts, complete-link ambiguity, prices differing materially,
type/location/area conflicts, optional fields, parking/condition differences,
stale existing members, preserve-existing updates, area boundaries and infinity.
Separate tests enforce stale-member rejection, same-source review-only behavior,
and bounded assignment query count against 500 clusters.

Validation: 1,028 full-suite tests passed (261.79 seconds). The targeted source,
inventory, clustering, database, Shared Buyer and Telegram regression run passed
473 tests (89.04 seconds). All nine new assignment regression cases, including
the six old/new equivalence combinations, passed in the full suite. Ruff,
`git diff --check`, and `pip check` passed. Python 3.14.7, pytest 9.1.1 and
Ruff 0.16.10 were installed in a fresh isolated environment with documented
`pip install -e ".[dev]"`; pip 26.2.1 reported no broken requirements.

## Final measured results

Eight sequential before/after pairs used full import mode and the identical fixed
datasets. The table uses arithmetic means of **all** repetitions: three at 20 rows,
two each at 500 and 1,000, and one at 4,300. The large historical run already took
over 22 minutes, so it was not repeated. Counts and result hashes were identical
across repetitions. No concurrent tests or other benchmarks ran during these
timings; shared-machine load and SQLite commit latency still introduce variation.
These synthetic timings do not promise a particular real-production runtime.

| Existing | New | Runs | Assignment before (s) | After (s) | Speedup | Comparisons before / after | Assignment SQL before / after | Equivalent |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :---: |
| 20 | 20 | 3 | 1.132 | 0.596 | 1.90x | 590 / 22 | 610 / 120 | Yes |
| 500 | 50 | 2 | 29.808 | 1.029 | 28.96x | 26,225 / 55 | 25,900 / 300 | Yes |
| 1,000 | 50 | 2 | 62.882 | 1.230 | 51.14x | 51,225 / 159 | 50,900 / 300 | Yes |
| 4,300 | 200 | 1 | 1,016.729 | 4.789 | 212.32x | 879,900 / 2,334 | 871,100 / 1,200 | Yes |

| Existing | Full import before (s) | After (s) | Speedup | All SQL before / after | Mean candidate rows before / after per assignment |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 20 | 2.258 | 1.971 | 1.15x | 918 / 428 | 29.50 / 1.10 |
| 500 | 38.598 | 9.821 | 3.93x | 29,358 / 3,758 | 524.50 / 1.10 |
| 1,000 | 88.449 | 29.172 | 3.03x | 57,358 / 6,758 | 1,024.50 / 3.18 |
| 4,300 | 1,335.974 | 288.598 | 4.63x | 898,708 / 28,808 | 4,399.50 / 11.67 |

Every run assigned all requested new listings. The 4,300-row case ended with 4,500
memberships in 4,400 clusters: 100 counterparts joined existing clusters and 100
new properties formed singletons. All cluster IDs, memberships, match types,
scores and evidence matched byte-for-byte in the result digest. All eight import
summary pairs matched, including creation/update counts, filtering, opportunity
shortlisting and final buyer recommendation classes. Large-case stored-result
SHA-256: `579411d6924027b2601fa22bc002f101a7e501b4322a09995f060b359ebad4b4`.

All individual wall times (before / after, seconds):

| Existing | Assignment repetitions | Full import repetitions |
| ---: | --- | --- |
| 20 | 1.125, 1.138, 1.135 / 0.599, 0.664, 0.526 | 2.290, 2.228, 2.257 / 1.724, 2.541, 1.648 |
| 500 | 28.449, 31.168 / 0.972, 1.086 | 37.000, 40.197 / 9.503, 10.138 |
| 1,000 | 60.859, 64.905 / 1.083, 1.376 | 84.018, 92.881 / 29.860, 28.485 |
| 4,300 | 1,016.729 / 4.789 | 1,335.974 / 288.598 |

Phase measurements at 4,300 existing + 200 new rows:

| Phase | Before (s) | After (s) |
| --- | ---: | ---: |
| Seed upsert wall time | 3.261 | 3.116 |
| Initial opportunity scoring | 0.0254 | 0.0249 |
| Assignment SQL read execution | 203.290 | 0.685 |
| Assignment similarity comparison | 76.926 | 0.159 |
| Assignment SQL write execution | 0.604 | 0.300 |
| Assignment total, including conversion and commits | 1,016.729 | 4.789 |
| Full import, including read-only ranking/review | 1,335.974 | 288.598 |

The similarity/SQL measurements are nested within assignment wall time, not
additional phases to sum. Persistence statements remain 400 before and after;
assignment reads drop from 870,700 to 800. Opportunity scoring is unchanged and
was not the root cause. The strongest improvement is algorithmic: six assignment
statements per new listing instead of one per cluster, and candidate-density
comparisons rather than comparisons with every persisted listing. On the two
50-new-row cases, doubling existing inventory nearly doubled old assignment time,
while new assignment time increased only modestly. This does not remove the
remaining O(N) database candidate scans or worst-case dense complete-link work.

The full-import improvement is smaller because the separate read-only ranking and
possible-duplicate passes remain unchanged and now dominate. A follow-up profile
of the same script in import mode (500 existing rows + one counterpart) measured
20.33 seconds total under cProfile, 20.18 in `buyer_ranking_candidates` and 0.048
in assignment. Two `group_possible_duplicates` calls took 10.88 cumulative seconds;
200,000 possible-prefilter calls took 8.66 seconds; 242,298 `normalize_text` calls
took 8.14 seconds. These nested times overlap. Per-listing effective enrichment
and target resolution also remain (4.37 and 2.81 cumulative seconds). This confirms
that the separate read-only pipeline has become dominant, rather than scoring or
cluster persistence. Its all-pairs review scans, repeated normalization, per-row
enrichment queries and repeated market statistics are candidates for a separately
profiled change, preserving their own presentation/market-context semantics.

## Integration status and next step

The branch is ready for controlled integration review. Only assignment query
selection changed in production code. The benchmark and frozen oracle remain as
maintainable development tools; no raw profiles, databases, runtime credentials,
backups or real manually saved snapshots are tracked. Production SQLite, workers,
Scheduled Tasks, Telegram delivery and operational Shared Buyer activation or
migration were not touched. Main is not merged, pushed or deployed by this task.

Recommended next step: review this branch, integrate it into
`integration/domiporta-shared-buyer`, and rerun regression checks in that isolated
integration worktree before scheduling any controlled production rollout. That
next step is not performed here.
