# Controlled enrichment apply validation

Base: `959732bd6151fbb0939f2b92caa25e610aac0365`.
Branch: `feature/enrichment-apply`; isolated worktree `worktrees/enrichment-apply`.
No merge, deployment, production maintenance or production database application occurred.

The fixed reviewed planning manifest remains unchanged at SHA-256
`e68e4a558dec0fb84c3509d650e4972ade3306bf14bc1bd87db0971b12f3e50b`.
The verified source snapshot remains unchanged at SHA-256
`aafd08fc78c80fd89db22c3327a51d3e4f9945ae72c49bd53bf3410746552ecf`.

Final disposable audit:
`D:\Projects\krakow-property-radar\enrichment-audit\20261007T182150Z\apply-path-validation-20261007T185224Z`.
Its `summary.json`, `rehearsal-proof.json` and `derived-diagnostics.json` contain exact
before/after values, field differences, table fingerprints and scoring reasons.
Both databases were created with SQLite backup from the verified snapshot, never live
production. The same mutation engine produced identical results on both disposable copies.

| Check | Result |
| --- | --- |
| Reviewed fact changes | Exactly 73: 33 parking, 13 construction year, 27 condition |
| Derived scoring scope | 73 evaluated; 64 necessary derived refreshes |
| Persisted score differences | 47 |
| Persisted reason differences | 46 |
| Rejected/deferred protection | All 15 rejected and eight deferred rows unchanged |
| Unapproved listings | Entire rows unchanged |
| Parking description | Unchanged on every listing |
| Special parking metadata | 1 PLN promotional garage; optional extra 100,000 PLN garage preserved |
| Integrity / FK | ok / zero violations |
| Listing count | 4,418 before and after |
| NEW / PRICE_DROP | 77 / 5 before and after |
| Price history | 40 before and after |
| Outbox / delivered | 82 / 82 before and after |
| Other tables | All fingerprint-identical |
| Telegram / production task actions | None |

Focused tests cover manifest/count/disposition/guard refusal, stale identity/evidence/old
values, new listing and cluster manual overrides, stronger conflicting facts, exact scope,
metadata protection, construction/condition semantics, rowcount failure, all-or-nothing
rollback, trigger side effects, derived scope, engine equivalence, maintenance failure,
post-commit attention and crash/resume checkpoints including commit-before-progress.
The actual shared maintenance/session lifecycle runs with a synthetic task backend only.

Validation commands:

```powershell
.\.venv\Scripts\python.exe -B -m pytest tests/test_enrichment_apply.py tests/test_enrichment_readiness.py tests/test_headless_remediation.py tests/test_maintenance.py tests/test_maintenance_session.py -q
.\.venv\Scripts\python.exe -B -m pytest -q
.\.venv\Scripts\python.exe -B -m ruff check .
.\.venv\Scripts\python.exe -B -m pip check
git diff --check
```

Focused validation: 370 cases passed (369 in the grouped run plus the corrected safe-stop
assertion on rerun); all 370 also passed in the final full suite. Full pytest:
**1,548 passed in 641.65 seconds**. Ruff, pip check and git diff --check passed.
Production main remained clean at the base;
live production SQLite was never opened by this validation task. No production task/process
control, maintenance entry, Telegram operation or scoring-policy change occurred.

See [headless_enrichment.md](headless_enrichment.md) for the deployment/authorization
boundary and exact future plan, execute, resume and recovery commands. Readiness for
code-only deployment does not authorize production enrichment; the later production plan
must freshly match every reviewed guard and refuse any drift.
