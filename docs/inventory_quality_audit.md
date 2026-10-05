# Offline inventory quality audit

Run against an explicitly supplied, consistent SQLite snapshot and keep generated
reports outside Git worktrees:

```powershell
.\.venv\Scripts\python.exe -m app.monitoring.inventory_quality_audit `
  --database D:\local-audits\snapshot.db `
  --output-dir D:\local-audits\quality `
  --as-of-year 2026
```

The command opens SQLite using `mode=ro` and `PRAGMA query_only=ON`. It does not
initialize or migrate the database, load environment credentials, fetch websites,
send notifications, rescore listings, or compute duplicate pairs. It reads existing
cluster memberships and foreign-key integrity only. Use SQLite's backup API from a
read-only source connection to obtain a consistent snapshot while writers remain
online; copying a live database file can omit journal/WAL state.

Outputs are deterministic JSON (including compact listing-ID finding evidence) and
a Markdown summary. They contain production-derived facts and must remain local;
do not commit them or the snapshot. The explicit as-of year avoids date-dependent
threshold drift. Inventory means all stored rows: the schema has no active/deleted
availability flag. This command expects the application's `listings` schema; it
checks optional side-effect/cluster tables when present.

Coverage is the proportion of nonmissing, non-UNKNOWN values, not proof of accuracy.
Nullable booleans distinguish true, false and missing/unknown. A false boolean is
known evidence, never an absent value. Room counts are persisted-model coverage,
not proof that every portal supplied the value independently. Raw source facts are
reported separately from manual enrichments; buyer reports may overlay verified
manual facts and fall back to explicit condition wording locally.

Numeric thresholds and confidence labels are in the generated summary. Nonpositive
price/area/rooms are definitely invalid; unusually large, small or future values
are review candidates. Explicit developer finish is not move-in-ready. Condition
and parking text matches use existing local normalizers but remain REVIEW because
descriptions can discuss alternatives, public parking or unfinished attics.
Street marketing/title fragments are high-confidence contamination; length and
estate-label checks alone are possible contamination. Counts can overlap.

Source identity rules preserve existing namespaces: Otodom retains its `ID` prefix,
OLX decimal card IDs are not assumed equivalent to compact URL tokens, and title
slugs on Otodom/OLX do not prove property type. No cross-source similarity is
interpreted as identity equivalence. Fallback identities and opaque tracking URLs
are evidence gaps, not automatically identity corruption. Before any proposed
identity correction, check canonical/alias collisions in a separate approved task.

The JSON maps source/origin/type completeness, score distributions, text anomalies,
identity/URL candidates, and persisted structural findings. Receipt provenance,
source HTML re-parsing, full location contradiction review, effective manual
overlays and roadmap decisions still require a contextual audit. The command does
not claim to prove the absence of those semantic problems. Receipt tables for
historical email processing cannot prove manual saved-HTML backfill completeness.

Remediation labels: A = deterministic local candidate; B = local evidence reparse;
C = future monitoring/email; D = external/manual enrichment; E = human buyer review.
These labels identify follow-up work; this command never applies corrections.
