# Enrichment readiness integration

This integrates the existing read-only analyzer with current main. It does not
deploy, analyze live production, apply enrichment, or authorize those operations.

## History and scope

- Main base: `cc2e1a6632d6eca1caf6a2cf99a4be3e711b907b`.
- Enrichment source: `42bad26a4baffb8f7260c3498f6f82a23b7f962d`.
- Merge: `15a16f09496dabc696617f62afb6a5c353d62184`, preserving both parents.
- Branch/worktree: `integration/enrichment-readiness`,
  `D:\Projects\krakow-property-radar\worktrees\enrichment-integration`.
- The merge had no conflicts and required no application changes.

The source adds the analyzer package, standalone monitoring CLI, tests and runbook;
README gains its documentation link. This integration note is the only follow-up.
All existing application code, normalization, scoring, delivery, configuration,
dependencies, task definitions, maintenance and headless-remediation files remain
identical to main. Existing workers do not import the new analyzer.

## Guarantees reviewed

The CLI requires an explicit existing database and as-of year. It supports parking,
year, condition/all, source/listing filters, optional bound local evidence, and
JSON/Markdown on stdout. Ordering is deterministic for identical inputs.
SQLite uses `mode=ro`, `query_only`, a mutation-denying authorizer and a consistent
read transaction. Tests cover UPDATE/INSERT/DELETE, schema changes, ATTACH,
temporary tables, writable PRAGMAs, and committed WAL reads.

Parking needs explicit offer-attached evidence; public/street/nearby wording stays
ambiguous. Construction year remains distinct from renovation/modernization and
planned delivery. Developer standard remains unfinished; generic new-build wording
cannot propose finished condition. Conflicts are retained. Existing manual fields
on any cluster member block replacement, including under source/listing filters.

There is no apply command, repository initialization, implicit production discovery,
rescore, event/history/outbox/recommendation/decision write, delivery call, or
maintenance-session coupling. Existing local adapters supply bounded text and
identity only. No marketplace access or new source adapter is added.

## Disposable snapshot smoke tests

Tests copied only existing disposable artifacts into ignored
`logs/enrichment-integration/`; live production SQLite was never opened.
Two JSON CLI runs per copy produced identical bytes. Markdown also rendered.
All proposals retained explainable HIGH evidence/rules and no manual override.
Source files, copied DB bytes and complete logical dumps remained unchanged.

| Disposable input | Listings | Parking | Year | Condition | JSON CLI seconds |
| --- | ---: | ---: | ---: | ---: | --- |
| Existing historical readiness snapshot | 4,342 | 33 | 14 | 49 | 6.96 / 6.69 |
| Completed remediation's disposable rehearsal | 4,407 | 33 | 14 | 49 | 10.65 / 8.24 |

Both naturally produced 96 proposals; counts were not forced and are not fresh
production counts. The remediated copy classified conditions on 1205/1294 as
`ALREADY_KNOWN` / `developer_standard`, with no replacement proposal.
Historical/rehearsal snapshot SHA-256 before and after respectively:

```text
43e88817976a7fbd7f62e1953054a33f9ff209cbcc9a47d32f47a3ffa290199c
95bc19815dbf1c5fdc5b85e65fb9ff949fc41c98b770ab5868a870e3c5c32929
```

Full JSON, Markdown, hashes and timings remain local/ignored in that directory.
No DB, evidence, credentials or audit output belongs in this commit.

## Validation

The existing isolated feature development environment (Python 3.14.7) was reused,
with imports verified to resolve to this integration worktree. No dependencies or
production environment were changed. Focused enrichment/manual/normalization/
headless/maintenance/launcher tests: **427 passed in 260.33 seconds**.
Full pytest: **1,506 passed in 521.06 seconds**. Ruff, pip check and working/staged
`git diff --check` passed. No production SQLite connection, task/process mutation,
maintenance entry or Telegram action was performed. Scoring policy is unchanged.

## Next separately authorized step

Review this branch for code-only integration into main; it is not deployed here.
After integration, obtain a fresh authorized SQLite-aware consistent snapshot of
remediated production and analyze a disposable copy with the deployed tool:

```cmd
.venv\Scripts\python.exe -m app.monitoring.enrichment_readiness --database "ABSOLUTE-FRESH-DISPOSABLE-SNAPSHOT.db" --as-of-year 2026 --field all --format json
```

Run the same command with `--format markdown` for review. Supply an optional
reviewed local evidence manifest explicitly. Historical reports are not application
manifests. Any future application needs separate authorization, expected-old/
identity/manual guards, rehearsal, maintenance and audits under the
[enrichment runbook](enrichment_readiness.md). No enrichment is applied here.
