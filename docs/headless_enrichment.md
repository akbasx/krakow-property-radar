# Controlled enrichment application

Production execution requires separate authorization after code-only deployment.
This branch does not authorize merging, deployment, maintenance entry or production writes.

The thin enrichment runner reuses `headless_remediation.Runner`, its durable lifecycle,
`Maintenance` adapter, existing Windows barrier/session, task classifier, exclusive-access
verification, SQLite backup, transaction audit and safe policy restoration. Small injected
data/plan/report hooks preserve the existing remediation defaults. There is no second
maintenance framework, ingestion call, environment bootstrap or marketplace access.

## Review seal and read-only planning

The accepted reviewed manifest has exactly 73 APPROVE rows: 33 parking, 13 construction
year and 27 condition. Its SHA-256 is
`e68e4a558dec0fb84c3509d650e4972ade3306bf14bc1bd87db0971b12f3e50b`.
The exact ordered reviewed entries are also pinned by digest at the mutation-engine boundary.
The 15 rejected and eight deferred candidates cannot be added by resealing an operation plan.
A different reviewed scope requires another code/review change, not a CLI override.

Use a standalone PowerShell console with VS Code closed for future execution. The existing
headless observer/process restrictions remain unchanged. After separately authorized
deployment, inspect clean `main == origin/main` at the approved deployment revision.
Then run the following sequence **only with separate production authorization**:

```powershell
$root = 'D:\Projects\krakow-property-radar\main'
$review = 'D:\Projects\krakow-property-radar\enrichment-audit\20261007T182150Z\enrichment-apply-manifest.json'
$sha = 'e68e4a558dec0fb84c3509d650e4972ade3306bf14bc1bd87db0971b12f3e50b'
$audit = 'D:\Projects\krakow-property-radar\enrichment-audit\' + (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ')
Set-Location -LiteralPath $root
git status -sb
git rev-parse HEAD origin/main
& .\.venv\Scripts\python.exe -B scripts\headless_enrichment.py dry-run --production-root $root --database "$root\data\property_radar.db" --reviewed-manifest $review --reviewed-sha256 $sha
if ($LASTEXITCODE -ne 0) { throw 'Dry-run refused; stop and review drift' }
& .\.venv\Scripts\python.exe -B scripts\headless_enrichment.py plan --production-root $root --database "$root\data\property_radar.db" --reviewed-manifest $review --reviewed-sha256 $sha --audit-dir $audit
if ($LASTEXITCODE -ne 0) { throw 'Plan refused; stop' }
$manifest = "$audit\manifest.json"
& .\.venv\Scripts\python.exe -B scripts\headless_enrichment.py execute --production-root $root --manifest $manifest --execute
```

`dry-run` uses SQLite `mode=ro`, `query_only`, and a consistent read transaction. It prints
all expected rows, hash, field counts, drift result, projected fact/derived changes and
diagnostics. It never enters maintenance, controls workers or writes a database.
`plan` performs the same checks and creates only a fresh external operation audit. It seals
the original review binding, current revision/tool code, scoring-profile hash, baseline,
exact rows and a separate receipt/state anchor. Original review inputs are never modified.
Do not reuse the original review directory as the operation audit. Plans expire after 24h.

Any approved-row drift aborts; there is no silent skip or already-correct substitution.
Checks include listing/source/source-ID/URL, exact missing expected value, full stored
evidence binding, manual-row presence/hash on all cluster members, cluster membership
hash and existing structured member facts. All guards must be explicitly supplied.

## Frozen execution and derived state

Only the deployed production-root tool can execute. The inherited lifecycle enters or
reconciles the exact recorded maintenance session, verifies SAFE FOR DB MAINTENANCE and
rejects ambiguous/unexpected workers. It never terminates workers. It creates a verified
SQLite online backup, checks integrity/FKs, freezes/revalidates all rows and rehearses the
identical mutation engine on a disposable backup copy before touching production.

The transaction uses `BEGIN IMMEDIATE`, revalidates again inside the lock, enforces exact
identity/source/old values and rowcount=1 per approved row, and asserts 73 direct field
changes. Any failed assertion rolls back the entire transaction. Complete table/row,
schema, identity, count and integrity/FK audits run before commit. Production must match
the rehearsed result, then pass a second post-write audit before safe exit.

Only `listings.has_parking`, `construction_year`, `condition` change as reviewed facts.
Parking type/payment metadata stays in the sealed review/evidence. Existing `description`
and `parking_description` are preserved byte-for-byte: the schema has no separate payment
or garage-type columns and no reviewed parking-description overwrite is authorized.
ID 2451 remains a quoted 1 PLN promotional garage space; ID 2672 remains an optional
additional 100,000 PLN garage. `has_parking=true` means offered availability, not free
inclusion or mandatory purchase. No public/street/nearby parking inference is accepted.
Construction years exclude renovation/modernization/planned/future delivery. Explicit
developer_standard remains unfinished; generic new-build inference is not executable.

All three facts influence the existing opportunity scorer. Recompute only approved IDs,
using unchanged `config/search_profile.yaml`, hard filter and opportunity/buyer scorers;
do not refresh unrelated listings. Write only necessary derived differences in:
`opportunity_score`, `opportunity_tier`, `is_shortlisted`, `scoring_reasons`,
`scoring_cautions`, `opportunity_scored_at`. Do not write timestamps or JSON formatting
alone. Runtime buyer rankings remain calculated on read; no recommendation, cluster,
buyer or identity table requires a write. No scoring weights/thresholds change.

All other tables remain fingerprint-identical, including price_history, notification_outbox
(NEW/PRICE_DROP/delivered), buyer decisions, manual enrichments and identity mappings.
There are no listing inserts/deletes, canonical URL changes, Telegram calls, Shared Buyer
activation, Daily Top Picks enablement or Telegram V2 launch.

## Durable phases, resume and recovery

Phases: PREFLIGHT, PLAN_VALIDATED, ENTER_PENDING, MAINTENANCE_ENTERED, SAFE_VERIFIED,
BACKUP_VERIFIED, FROZEN_MANIFEST_VERIFIED, REHEARSAL_PASSED, TRANSACTION_PENDING,
ENRICHMENT_APPLIED, POST_AUDIT_PASSED, EXIT_PENDING, EXIT_COMPLETED, HEALTH_VERIFIED,
COMPLETE. Sealed `state.json`, receipt and individual artifacts bind progress to the plan.
The report includes backup, exact row differences, scoring diagnostics and restored health.

After an interruption, inspect the same operation, then resume it instead of creating a
second plan/session. With the variables above retained in the standalone console:

```powershell
& .\.venv\Scripts\python.exe -B scripts\headless_enrichment.py status --production-root $root --manifest $manifest
& .\.venv\Scripts\python.exe -B scripts\headless_enrichment.py resume --production-root $root --manifest $manifest --execute
& .\.venv\Scripts\python.exe -B scripts\headless_enrichment.py report --production-root $root --manifest $manifest
```

Resume reconciles the recorded session ID. A crash after commit but before progress recording
is recognized only by the exact rehearsed full-database fingerprint, so it does not write
twice. A pre-commit crash rolls back and resumes from the verified frozen baseline. Unrecorded
backups, unknown sessions, changed seals, stale sessions and unexplained DB states fail closed.
Do not remove the barrier or restart tasks manually. A post-write mismatch retains maintenance
and records POST_WRITE_ATTENTION_REQUIRED. Never restore a backup blindly over committed
production; retain evidence and require a separately reviewed recovery decision.

Safe exit uses the existing exact policy journal, then observes restored runtime health.
Normal monitoring may resume after exit; it is distinct from the transaction's zero
delivery/event/history side-effect proof. Seals protect against accidental changes, not a
malicious local administrator. Tests use synthetic task backends and disposable SQLite only.
