# Buyer ranking performance

Base: `2a85b9b63232f6875dc541686cc095e5ee045404` (current `origin/main`).
Worktree: `worktrees/ranking-performance`, branch `perf/buyer-ranking`.
Production main was clean at pre-flight. The existing worktree already had the
requested base and branch. Clustering commit `66f7a5960dd441ee430a000c0f1feea29ea78ba7`
was inspected read-only; neither its implementation nor its worktree is modified.

## Access and scope

Only generated listings with `example.invalid` URLs and disposable SQLite databases
are used. No production credentials/database, portal access, workers, Scheduled
Tasks or message delivery are involved. No source adapter is added or changed.

## Original architecture (recorded before optimization)

`InventoryService.import_seeds` upserts accepted seeds, scores them and assigns
confirmed clusters, then calls `RecommendationService.buyer_ranking_candidates`.
The CLI ranking and Top Picks also enter `RecommendationService.candidates`.

1. `build_market_context_service` loads all records plus cluster memberships,
   reconstructs normalized models and chooses confirmed representatives using raw
   source completeness/freshness/ID. It filters observations by recency and valid
   price/area, then computes possible-duplicate sensitivity representatives.
2. `group_possible_duplicates` scans every pair through a coarse prefilter, whose
   city normalization is repeated per pair. It keeps only POSSIBLE assessments,
   then scans every existing group for each listing to build complete-link groups.
   It never writes cluster membership. Market sensitivity and final presentation
   each independently use this path on their respective input listing sets.
3. Recommendations reload all records, select confirmed representatives, and reload
   memberships for cluster sizes. For each recent representative, manual enrichment
   resolves its cluster representative again (schema inspection, membership and
   member queries/model conversion), then queries its verified manual facts.
4. Type and hard filters run on effective listings. Opportunity and buyer scorers
   retain their existing rules. Each eligible listing obtains market context:
   observation lookup is linear; both raw and sensitivity engines scan their
   observations and recompute full statistics for every requested cohort.
   Market observations deliberately use raw source facts rather than enrichment.
5. Each scored listing queries its most recent delivered recommendation, even for
   a read-only buyer report which does not consult delivery history.
6. Sorting uses buyer score, personal score, MATCH preference, city/area preference,
   freshness, database ID and source identity. Inventory rank precedes category
   filtering. Absolute recommendations precede relative ones. Buyer usefulness,
   delivery improvement/cooldown and possible-duplicate suppression follow their
   existing flags. Presentation chooses the earliest ranked POSSIBLE representative;
   market sensitivity uses completeness/freshness/ID instead.

## Profile before implementation

The unchanged 500-row generated inventory took 24.723 seconds under cProfile;
24.390 seconds were inside buyer ranking. It issued 2,088 SQL statements and
called duplicate text normalization 165,200 times and statistics calculation
540 times. Nested cumulative times (do not add them together):

| Function/path | Seconds | Calls |
| --- | ---: | ---: |
| Possible-duplicate grouping | 14.928 | 2 |
| Possible-duplicate pair discovery | 12.937 | 2 |
| Coarse possible prefilter | 12.267 | 105,360 |
| Duplicate text normalization | 10.531 | 165,200 |
| Manual effective listing | 4.564 | 440 |
| Manual target resolution | 2.338 | 440 |
| Market evaluation | 2.496 | 270 |
| Market cohort statistics | 2.318 | 540 |

These measurements justify optimizing read-only duplicate review, enrichment SQL
and cohort calculation; scoring and sorting are comparatively small. The earlier
clustering branch's hypothesis is confirmed independently on this branch's base.
Full `calculate_statistics` accounted for only 0.218 cumulative seconds; most of
the 2.318 seconds in `BenchmarkEngine.statistics` was rebuilding cohorts. Caching
that entire result removes both the scan and repeated calculation. The 1,190
`record_to_listing` calls accounted for 0.239 seconds and were not the dominant
baseline cost, so redundant inventory loads were left intact in this small change.

## Implemented changes and exactness argument

- Review-only pair discovery groups by the existing mandatory property type,
  normalized city and room count conditions. An area-sorted sweep stops at the
  first difference exceeding the existing 0.5 m² tolerance, using the same
  subtraction/comparison (including equal-infinity behavior). Every remaining pair
  still passes the unchanged prefilter and full matcher; there is no price bucket,
  rounded area boundary or new evidence rule. Pair arguments are restored to
  database-ID order before comparison, and final sorting is unchanged.
- Transient complete-link grouping builds a neighbour map from the same POSSIBLE
  pairs. A qualifying existing group can contain only neighbours, so groups with
  no such member cannot match. Only those groups are examined, in the original
  order, still requiring compatibility with every member and exactly one match.
  Ambiguity still creates a singleton. No cluster assignment/persistence changes.
- Ranking selects the same raw confirmed representatives before enrichment. The
  manual target resolver would choose that same ID, so ranking loads manual rows
  once and applies the identical extracted overlay to that representative's row.
  Nonrepresentative facts are never combined. Missing legacy enrichment/cluster
  tables retain their existing fallback. Ordinary manual reads/writes retain their
  target resolver. Raw market observations still exclude enrichment.
- Read-only buyer reports skip unused recommendation history. Other recommendation
  modes load one latest delivery per listing in a single SQL window query, using
  the original descending timestamp then descending ID order. Policy/cooldowns
  and score/feature improvement rules are unchanged.
- `SnapshotBenchmarkEngine` caches the original statistic function's result for
  each exact `(property_type, scope, scope_name)` during one context-service run.
  Exact names retain original wording/case, including absent-cohort results. Raw
  and possible-adjusted inventories have separate engines. Each run rebuilds them;
  general-purpose `BenchmarkEngine` remains uncached for mutable callers. Cohort
  filtering, medians, means, quartiles, percentages and confidence are unchanged.
- Possible presentation winners use a precomputed rank map instead of repeated
  `list.index`. The chosen position and the differing market representative rule
  remain unchanged.

No scoring, eligibility, buyer preferences, thresholds, notification policy,
market sample, source adapter, schema/index or dependencies change.

## Historical equivalence methodology

`benchmarks/ranking_reference.py` reads the original pipeline directly from the
pinned base commit with `git show` and compiles it into isolated module namespaces.
It preserves unchanged shared enum identities because consumer code uses `is`
checks. Old market, review, enrichment and recommendation computations are wired
together with scoped patches; neither a checkout nor an alternate database is
required. The pinned commit must be available in repository history.

`tests/test_ranking_performance.py` compares every detached candidate field and
every hard-filter decision/reason, without floating tolerances or score rounding.
It also compares exact rendered buyer reports, Top Picks tables and Telegram
message text, using shared unchanged recommendation enum identities in the oracle.
It covers ordinary recommendation delivery history, buyer-only/report flags,
possible preservation, apartment/house type filters, score floors and top limits
1/5/200. Inputs include all condition values, unknown condition/year, three parking
states, both inventory origins, city/outside-city and confirmed cross-source
clusters with conflicting nonrepresentative manual facts. Direct market tests
compare all full statistics, labels, confidence and possible sensitivity; casing,
absent scopes, age windows, and fresh-run manual edits are exercised. Review tests
compare pair evidence and orientation at area boundaries, infinities, scoping,
score thresholds and same-source settings. Random seeded compatibility graphs
exercise sparse/dense complete-link behavior and ambiguity. Missing optional
legacy tables and a bounded read query count are tested. No real message delivery.

The initial loader validation exposed its recreated enum identities; it was fixed
before measuring historical results. The initial import-summary serialization
also exposed Python's `asdict(Counter)` reconstruction; actual filter counts are
now serialized as a plain dictionary. Neither fix changes application behavior.

## Reproducible benchmark

From this worktree's isolated environment (documented `pip install -e ".[dev]"`):

```powershell
.\.venv\Scripts\python.exe -m benchmarks.buyer_ranking --compare --sizes 500 1000 --repeat 3 --output .cache/ranking-final.json
.\.venv\Scripts\python.exe -m benchmarks.buyer_ranking --compare --sizes 4300 --repeat 1 --output .cache/ranking-large.json
.\.venv\Scripts\python.exe -m benchmarks.buyer_ranking --compare --mode import --batch 20 --sizes 500 1000 --repeat 3 --output .cache/import-validated.json
.\.venv\Scripts\python.exe -m benchmarks.buyer_ranking --compare --mode import --batch 20 --sizes 4300 --repeat 1 --output .cache/import-large.json
.\.venv\Scripts\python.exe -m benchmarks.buyer_ranking --sizes 500 --repeat 1 --profile --output .cache/ranking-after-profile.json
```

Each measurement creates a temporary file SQLite database, initializes it and
inserts deterministic fixtures outside the timer. An unreported 20-row warm-up
runs for both implementations. Paired old/new order alternates each repetition;
all repetitions are retained and arithmetic means are reported. Synthetic fields
and source identities rotate deterministically; no network or environment files
are read. Benchmark settings are patched to defaults and time is fixed in memory.
SQL listeners count statements, repeated parameterized templates and repeated
statement/parameter combinations. Lightweight wrappers count duplicate
normalization and full statistic calculations and time filter/scoring, market
setup/loading/evaluation, both review passes, sorting keys and ranking entry point.
Nested phase times overlap. cProfile supplies further conversion/normalization and
sorting detail but its diagnostic times are excluded from speed ratios.
The first small/medium import series revealed asymmetric normalization counter
coverage: historical review was counted, but the unchanged current assignment
namespace was not. The counter now covers both namespaces in historical import
mode and the shared namespace in optimized mode. That calibration series remains
in `.cache/import-final.json`; final import measurements use the corrected harness
and `.cache/import-validated.json`. No production or ranking-only changes were
needed. All six preliminary import summaries matched. Their retained wall times
(before / after, seconds) were 500: `9.3232, 8.3083, 9.1274 / 3.9002, 2.8013, 2.3262`;
1,000: `22.3593, 15.9250, 17.4871 / 3.0360, 2.8329, 2.6966`. They are recorded as
calibration evidence rather than combined with final measurements made with
different counter coverage; none was selected or excluded on runtime grounds.

Ranking wall time is the `ranking_total` phase; harness wall time additionally
includes detaching every result for hashing. Result digests include all listing,
filter, score/explanation, rank, context/confidence and overlap fields. Hashes must
match for every before/after pair; the harness fails on a mismatch. Raw profiles
and JSON stay in ignored `.cache`; temporary databases are automatically removed.

The import workflow executes the real `InventoryService.import_seeds` with 20
existing identities, five new accepted listings and five rejected new listings.
Some existing generated inputs fail hard filters; accepted ones are really
upserted and rescored. Original confirmed-cluster assignment remains unchanged in
both modes. Import summaries are compared exactly. This isolates the end-to-end
benefit of ranking changes alone; synthetic timings do not predict production
backfill duration.

## Small and medium ranking results

Arithmetic means of all three pairs; ranking time excludes result serialization:

| Inventory | Scored | Returned | Before (s) | After (s) | Speedup | SQL before/after | Duplicate normalization before/after | Statistics before/after |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 500 | 270 | 252 | 12.543 | 1.516 | 8.27x | 2,088 / 10 | 165,200 / 3,108 | 540 / 16 |
| 1,000 | 548 | 507 | 42.112 | 2.605 | 16.16x | 4,172 / 10 | 662,760 / 7,497 | 1,096 / 16 |

Every corresponding result digest matches, as do counts across repetitions.
All ranking wall times (before / after, in measurement order within each mode):

- 500: `19.2332, 10.1986, 8.1979 / 2.5830, 0.9209, 1.0439` seconds.
- 1,000: `44.8719, 35.5465, 45.9170 / 3.1265, 2.5424, 2.1471` seconds.

Harness means including full result detachment: 500 `12.722 / 1.699` seconds;
1,000 `42.414 / 2.910` seconds. Duplicate query templates fell from `2,079 / 4`
and `4,163 / 4`; identical statement/parameter repeats fell from `883 / 4` and
`1,761 / 4`. Repeated PRAGMA schema checks account for the four remaining repeats.

The original multi-size command was stopped after all six 500-row and all six
1,000-row measurements were persisted, before a large result completed. Those
measurements were retained unchanged. The large benchmark runs separately with
one before/after pair to avoid costly repeated quadratic baselines. There is no
excluded completed measurement. Shared-machine load introduces appreciable wall
time variation; counts and exact result digests are more stable evidence. No
other tests or benchmarks from this task ran during timed benchmark measurements.

## Production-scale synthetic ranking result

One paired measurement at 4,300 listings, with both implementations warmed up:

| Inventory | Scored | Returned | Before (s) | After (s) | Speedup | SQL before/after | Duplicate normalization before/after | Statistics before/after |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 4,300 | 2,348 | 2,177 | 690.634 | 35.988 | 19.19x | 17,898 / 10 | 12,178,494 / 66,168 | 4,696 / 16 |

Harness wall time including full candidate detachment was `693.467 / 40.055`
seconds (17.31x). Duplicate normalization fell 99.46%, statistics calculations
99.66%. Repeated query templates fell `17,889 / 4`, and exact repeated queries
`7,559 / 4`. All 2,177 full candidate results match exactly; digest:
`108afc652e1853f63cded480eb6e5bc75b309534c086211c87d676dcf68e2ef3`.

| Nested phase at 4,300 rows | Before (s) | After (s) |
| --- | ---: | ---: |
| Market candidate loading | 0.835 | 3.932 |
| Market duplicate review | 310.872 | 7.610 |
| Market setup, including those phases | 311.789 | 12.356 |
| Hard filtering | 0.637 | 0.833 |
| Opportunity scoring | 0.877 | 1.401 |
| Per-listing market evaluation | 106.971 | 12.103 |
| Buyer assessment | 1.263 | 2.125 |
| Sorting keys | 0.205 | 0.076 |
| Ranking duplicate review | 215.201 | 2.196 |
| Total ranking | 690.634 | 35.988 |

Shared-machine variation also affects unchanged phases, such as record loading
and scoring; these numbers are observations, not claims that unchanged code sped
up or slowed down. The data size and result counts stay identical. This single
large pair supports a material algorithmic improvement, not a statistical latency
guarantee or an exact prediction for production imports.

Remaining work is now distributed across loading/conversion, buyer/scoring
normalization, narrowed review comparisons and per-listing market evaluation.
Observation lookup in market context remains linear per listing. Review work can
still be quadratic for dense cohorts because every qualifying pair may require
the unchanged assessment; no semantic approximation is introduced to cap it.

The post-change 500-row cProfile diagnostic measured 2.436 seconds in ranking:
two review passes took 0.916 cumulative seconds, duplicate normalization 0.566
(3,108 calls), market context evaluation 0.260, model conversion/loading roughly
0.330 in the market load, opportunity scoring 0.163 and buyer assessment 0.190.
The linear observation-search generator accounted for 0.166 seconds. Unlike the
baseline, cost is no longer dominated by millions of unrelated comparisons and
per-listing SQL. These diagnostic times remain excluded from speed ratios.

## Full import-like results

The corrected harness runs the real upsert/initial scoring/confirmed assignment/
ranking/summary workflow. Three paired repetitions at the small and medium sizes:

| Existing inventory | Batch rows | Before (s) | After (s) | Speedup | All SQL before/after | All duplicate normalization before/after | Full statistics before/after |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 500 | 30 | 5.890 | 1.606 | 3.67x | 2,553 / 455 | 173,674 / 9,246 | 546 / 16 |
| 1,000 | 30 | 18.934 | 4.012 | 4.72x | 4,977 / 805 | 674,510 / 18,236 | 1,100 / 16 |
| 4,300 | 30 | 217.276 | 11.291 | 19.24x | 21,013 / 3,115 | 12,225,720 / 110,589 | 4,700 / 16 |

Every before/after import summary matches. SQL reductions come from read-only
ranking; persistence and confirmed assignment run the identical implementation.
Smaller import gains reflect unchanged writes/transactions and assignment work.
Final wall times, including all three runs without exclusions (before / after):

- 500: `5.7883, 5.7454, 6.1377 / 1.6342, 1.3426, 1.8411` seconds.
- 1,000: `17.8266, 16.0128, 22.9624 / 2.7649, 2.8768, 6.3941` seconds.

The large import is one pair: `217.2763 / 11.2908` seconds. Ranking inside that
workflow fell `210.3798 / 5.8992` seconds (35.66x); hard filtering and both scorer
call counts stayed identical (3,816 / 2,357 opportunity / 2,350 buyer assessments).
Import summary digest:
`a620115417b17d6762bf82c6a0130c48c6aafd5b2f26c868439fee00b3e1fb74`.
The difference between isolated and import absolute timings also illustrates the
shared machine's substantial load variation: they are separate paired experiments
with slightly different post-import inventories, not comparable latency forecasts.

## Validation and integration scope

The broad targeted buyer/scoring/market/inventory/condition/manual facts/filter/
cross-source clusters/Shared Buyer/Telegram/presentation/notification family run
passed 468 tests in 270.40 seconds. The newly added empty eligible inventory test
then passed separately. After strengthening exact formatting equivalence and
correcting benchmark counter coverage, all 44 performance equivalence/regression
tests passed in 42.08 seconds. Ruff, `pip check` and `git diff --check` pass.
Full `python -m pytest -q`: **1,063 passed in 219.90 seconds**. The isolated
environment uses Python 3.14.7, pip 26.2.1, pytest 9.1.1 and Ruff 0.16.10,
installed with documented editable development dependencies. `pip check` reports
no broken requirements. Final staged review includes only the ten listed source,
benchmark, test and report files. This branch is ready for isolated integration
review, subject to combined validation after merging both optimizations there.

Files changed: `app/analytics/market_benchmark.py`,
`app/deduplication/cross_source.py`, `app/manual_enrichment.py`,
`app/monitoring/market_benchmark.py`, `app/recommendations/service.py`,
`benchmarks/__init__.py`, `benchmarks/buyer_ranking.py`,
`benchmarks/ranking_reference.py`, `tests/test_ranking_performance.py`, and this
report. No dependency, scoring/filter/notification setting, schema or migration
changes. All runtime artifacts are ignored or external temporary files.

The clustering branch changes confirmed assignment; this branch changes separate
read-only POSSIBLE review functions in the same module. There is no shared
interface change and no clustering implementation was copied into this branch.
The one-line benchmark package initializer matches the existing clustering branch
to avoid an add/add conflict. Its worktree/branch remain at the completed commit.

Recommended sequence: create an isolated integration checkout from current
`origin/main`, integrate clustering commit
`66f7a5960dd441ee430a000c0f1feea29ea78ba7`, then the validated `perf/buyer-ranking`
commit. Run the full suite and both deterministic benchmarks against the combined
tree, including import mode and legacy/Shared Buyer presentation checks. Review
the independent data-correctness/operations branches separately before adding them
and rerunning combined checks. Schedule any production rollout only after explicit
approval of that integration result. This task performs no merge or deployment.

Production SQLite, credentials, workers, Scheduled Tasks and operational Shared
Buyer activation were untouched. No real Telegram message was sent. No secrets,
database backups, generated databases, raw profiles or real manually saved HTML
are included in the commit.
