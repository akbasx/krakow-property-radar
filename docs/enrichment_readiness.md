# Offline enrichment readiness

This command proposes missing parking, construction-year and condition facts from
existing local evidence. It never applies them. Access/compliance: SQLite and
explicitly supplied local files only; no portal requests, link following, Gmail
access, browser automation or anti-bot bypass. No credentials or `.env` are loaded.
It is independent of ingestion, buyer scoring, maintenance and Telegram delivery.

## Evidence inventory and boundaries

Inspection covered the normalized model, ORM schema/conversion, shared condition
and alert-fact normalizers, manual enrichment/proposal/review tooling, all six
saved-HTML adapters, email parsers, buyer filters/ranking and inventory audit tools.

| Local evidence | Treatment |
| --- | --- |
| `listings.title`, `description`, `parking_description` | Batched, field-labelled textual evidence. Description may be a short card/email excerpt, not a complete offer. |
| `has_parking`, `construction_year`, `condition` | Current source facts; false parking is known. Existing facts are never replacement proposals. |
| `manual_listing_enrichments` | Verified structured overrides. Any non-NULL field blocks automatic proposals, including explicit unknown or malformed values. |
| `property_cluster_members` | Existing membership only, to protect manual overrides across all members. No new clustering or transfer of facts between portal listings. |
| `data/enrichment_input/<ID>.txt/.html` | Existing single-listing inputs can be explicitly identity-bound through a local evidence manifest. No directory discovery. |
| `data/inventory/otodom`, `data/manual_inventory/<source>` | Existing manually saved results; optional explicit manifest entries reuse source adapters. No implicit reads from production directories. |
| JSON/CSV inventory exports and parser outputs | Import persists normalized fields. Original files are not automatically searched. Saved-result parser outputs supply identity/title/description, not blindly trusted booleans or conditions. |
| Raw attributes | No general raw-attribute JSON column/table exists in this revision. Source-specific labels retained in descriptions remain usable. |
| Email HTML/text | Original messages are not stored in listings. No Gmail retrieval; an explicitly supplied local single-listing excerpt can be used. |
| Backfill receipts, identity aliases, cluster evidence, history | Receipts prove processing, aliases prove identity continuity and cluster evidence proves grouping; none independently establishes these three facts. Aliases are not guessed for file matching. |
| Buyer notes, viewing evaluations, decisions, translated titles, photos, price/year/neighbourhood and scores | Not extraction inputs. Buyer notes are intentionally never machine-processed; viewing impressions are separate from portal condition. |
| Provenance | There is no dedicated persisted enrichment-provenance table. This report carries review evidence and optional file SHA-256; no schema changes. |

## Evidence and dispositions

Every listing/selected-field record includes DB listing ID, source/source listing
ID, current/proposed value, evidence types, excerpts, extraction rules, confidence,
conflicting evidence, protected manual overrides and disposition. Each evidence
item retains its own value and rule. Local-file evidence additionally records
absolute file path, SHA-256 and saved-card source identity when available.

`HIGH` means a recognized explicit assertion that passes the conservative context
guards. It is a rule category, not a statistical probability or verification of
the advertiser's honesty. `LOW` means review evidence that cannot supply a fact.
Only a `PROPOSE` record contains a proposed value; every other disposition has
`proposed_value=null`. The report is review input, not an application manifest.

Precedence is deliberately conservative:

1. Any existing manual field on this listing **or any existing cluster member**
   gives `MANUAL_OVERRIDE_BLOCKED`. Automated disagreement and disagreement between
   manual records are retained explicitly. Runtime resolves a representative for
   overlays; readiness protects even stranded nonrepresentative overrides because
   changing fact completeness might change that representative. No owner is guessed.
2. Distinct direct values, disagreement with a known source value, or incompatible
   included/extra-purchase parking evidence gives `CONFLICT`. No first-match winner
   and no structured-versus-text winner is selected.
3. A known source value without direct conflict gives `ALREADY_KNOWN`.
4. One direct value for a missing field gives `PROPOSE`, unless contrary uncertain
   evidence or invalid bound local input requires `AMBIGUOUS`.
5. Weak evidence only gives `AMBIGUOUS`; no relevant evidence gives `NO_EVIDENCE`.

Manual values never become automatic proposals. NULL manual fields do not block
other fields. Existing invalid source values are preserved for separate quality
review; readiness does not repair them. Legacy `condition=new` remains a known
source value, with explicit developer-standard disagreement reported as conflict.
Existing scoring/legacy compatibility functions are unchanged.

## Extraction rules

Parking requires offer-attached evidence: a labelled `parking: tak/nie`, explicit
absence of parking/a parking space, inclusion in price, a belonging/private/owned
space, a unit explicitly with a garage, or explicit extra-purchase availability.
Private parking may be true even when extra-paid; it does not imply free parking.
Garage absence alone does not prove absence of all parking. Generic garage/parking
mentions, garage-related accessories, parking nearby/public/on-street, surrounding
infrastructure and hypothetical/question wording remain ambiguous. Positive and
negative assertions are collected independently without counting a positive
substring inside a negative assertion. Type (`garage`, `underground`, `outdoor`,
`unspecified`) and payment (`included`, `extra_paid`, `mandatory_extra_purchase`,
`quoted_price`, `unspecified`) stay evidence metadata: the architecture has only a
nullable parking boolean, not separate cost/type facts. A quoted garage price is
not labelled included. Incompatible payment evidence blocks a proposal.

Years require a four-digit explicit construction label, completed-build assertion
or building-from-year statement, in Polish or supported English wording.
Plausibility is 1800 through as-of year + 10; construction proposals additionally
must be at or before as-of year, unplanned and unqualified. Approximate, alternate,
negated, malformed and multiple conflicting years are never guessed. Delivery,
renovation and modernization evidence retains `year_kind`; future/planned flags
are explicit. A delivery year, even in the past, does not become a construction
year. There is no separate delivery/renovation/modernization column, so these
remain deferred review cases.

Condition reuses the shared classifier's vocabulary and phrase meanings:
`modern`, `fully_renovated`, `needs_renovation`, `developer_standard`, `unknown`.
The existing vocabulary treats explicit move-in-ready wording and very good
condition as `fully_renovated`; readiness preserves that compatibility and records
the exact phrase rather than claiming proof of a general renovation.
`wymaga remontu` maps to `needs_renovation`; Polish and explicit English equivalents
are tested. Developer standard requires finishing and never receives a modern/new
proposal. New-build/primary-market wording alone is unknown. All matching phrases
are examined for conflict. Negations, alternatives, future/hypothetical statements
and partial-property/roof/building/attic/balcony renovation references stay review
evidence. No condition inference from photos, age, price, area or location.

## Source-specific saved-file handling

The optional manifest uses existing independent `*HtmlSnapshotParser` adapters:

| Source | Existing local boundaries used |
| --- | --- |
| Otodom | Listing-card/title/location selectors and canonical/fallback identity. Results generally carry title/location only; missing detail facts stay missing. |
| OLX | Native card identity, title and explicit card parameters. Decimal IDs are not equated to compact URL tokens. No condition/parking inferred from generic page text. |
| Morizon | `propertyUrl` card and isolated `.description__content`; retained explicit `Rok budowy`, parking and condition labels. |
| Gratka | Same shared card facts, with Gratka's validated source identity and result section. |
| Nieruchomosci Online | Existing tile identity and dedicated attributes; construction-year attribute is retained in the parsed description. Archive/nearby/agency regions retain existing exclusions. |
| Domiporta | Validated offer/unit identity and bounded title/description from the results wrapper. |

Adapter-rejected cards, unmatched identities and parser failures are reported and
deferred. No cross-source matching, inferred aliases, raw embedded script/JSON
harvesting or whole-results-page regex. Duplicate cards cause refusal of that file
because existing adapters discard later copies; use a reviewed single-listing
excerpt. Invalid bound detail files block missing-field proposals for that listing;
invalid saved-results files block missing-field proposals for that source until
the file is reviewed. This favors missing facts over hidden contradictory evidence.

## CLI

Both DB path and as-of year are required. JSON and Markdown go to stdout only;
PowerShell can write them explicitly with UTF-8 encoding:

```powershell
.\.venv\Scripts\python.exe -m app.monitoring.enrichment_readiness `
  --database D:\local-audits\snapshot.db --as-of-year 2026 --field all `
  --format json | Set-Content -Encoding utf8 D:\local-audits\readiness.json

.\.venv\Scripts\python.exe -m app.monitoring.enrichment_readiness `
  --database D:\local-audits\snapshot.db --as-of-year 2026 --format markdown `
  | Set-Content -Encoding utf8 D:\local-audits\readiness.md

.\.venv\Scripts\python.exe -m app.monitoring.enrichment_readiness `
  --database D:\local-audits\snapshot.db --as-of-year 2026 --field parking `
  --source otodom --listing-id 123 --listing-id 456 --format json
```

Optional `--evidence-manifest D:\local-audits\local-evidence.json`:

```json
{
  "version": 1,
  "files": [
    {
      "kind": "listing_text",
      "listing_id": 123,
      "source": "otodom",
      "source_listing_id": "IDexample",
      "path": "inputs/123.txt"
    },
    {
      "kind": "saved_results",
      "source": "nieruchomosci_online",
      "path": "saved/apartments.html"
    }
  ]
}
```

`listing_html` also requires the explicit three-part identity binding. Such input
must be a caller-reviewed **single-listing excerpt**, not a page with other offers.
Navigation/scripts/styles are removed; inline formatting preserves label/value
association and block boundaries. Relative paths resolve against the manifest.
Saved results join only exact `(source, source_listing_id)` matches. Files are not
freshness proof: reviewers must compare observation dates before future application.

Rows sort by `(listing_id, field)`; evidence order is stable for identical input.
Timing is kept outside the deterministic report. Filtered runs still load all
manual/cluster evidence so filtering cannot remove override protection. Database
or manifest-level errors return exit 2; file-level diagnostics appear in reports.
Successful analysis is not permission to apply.

## Read-only guarantees and measurements

The analyzer resolves only the supplied existing file and opens its encoded SQLite
URI with `mode=ro`, sets `PRAGMA query_only=ON`, and installs an authorizer rejecting
mutations, schema changes, ATTACH, writable PRAGMAs and temporary table creation.
A read transaction pins the batched DB loads. It never initializes/migrates an ORM
repository, changes enrichment/event/history/outbox/recommendation/buyer tables,
rescores, creates maintenance state or calls delivery. WAL reads honor committed
state without using unsafe `immutable=1`; SQLite reader coordination can involve
its normal shared-memory locks. Use consistent disposable snapshots for this work.
Tests prove unchanged main-file bytes and complete logical dumps; a separate WAL
test proves unchanged main/WAL bytes and logical contents while a writer connection
retains the sidecars. Batched SELECT count is constant, independent of inventory size.

The already-disposable inventory-quality snapshot dated 2026-10-05 09:21 UTC was
copied into this worktree's ignored `logs/enrichment-readiness/`. It predates
production remediation; **these are snapshot counts, not current production
counts**. No optional saved-file manifest was used in this measured run.

| Source | Evaluated | Parking proposals | Year proposals | Condition proposals | Conflicts | Ambiguous | Manual blocked |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Otodom | 1,237 | 24 | 2 | 46 | 3 | 183 | 2 |
| OLX | 22 | 0 | 0 | 1 | 0 | 7 | 0 |
| Morizon | 707 | 2 | 4 | 0 | 0 | 98 | 3 |
| Gratka | 665 | 4 | 8 | 1 | 0 | 119 | 0 |
| Nieruchomosci Online | 1,194 | 3 | 0 | 0 | 3 | 110 | 37 |
| Domiporta | 517 | 0 | 0 | 1 | 0 | 68 | 0 |
| **Total** | **4,342** | **33** | **14** | **49** | **6** | **585** | **42** |

13,026 evaluated fields: 96 PROPOSE, 1,655 ALREADY_KNOWN, 6 CONFLICT,
585 AMBIGUOUS, 10,642 NO_EVIDENCE, 42 MANUAL_OVERRIDE_BLOCKED. Seven fields carry
conflicting evidence including manual conflicts. All 96 proposals have HIGH direct
evidence. Direct proposal evidence includes 75 title and 25 description items;
rule items: 50 condition phrases, 33 parking assertions, 13 building-from-year and
4 completed-construction assertions. Evidence counts overlap when multiple
assertions support one field. Counts were not tuned to the historical estimates.

Measured analyzer runtime: 3.91 seconds while the full test suite was also running.
The largest synthetic fixture has 5,000 listings / 15,000 explicit fact proposals
and analyzed in 1.70 seconds. The query-count regression limits analysis to six
SELECTs regardless of inventory size (five with the full evidence schema).
Full row-level JSON, Markdown and hash/timing evidence remain local and ignored.
Snapshot SHA-256 before/after:
`43e88817976a7fbd7f62e1953054a33f9ff209cbcc9a47d32f47a3ffa290199c`.
Complete logical-dump SHA-256 before/after:
`802cf42621010f881626ae55383e8c9f112d89e8564a63ad35955fa4f5c5c239`.

## Future controlled application contract (design only)

No apply command is implemented here. After remediation completes, take a fresh
authorized consistent snapshot and rerun readiness on a disposable copy. Review
the evidence and freshness; exclude conflicts, ambiguities, manual-blocked and
stale/mismatched identities. Do not use this old snapshot's counts as production
targets. Then prepare a separately reviewed application manifest containing:

- Manifest/rules/schema versions, code revision, snapshot fingerprint and explicit
  DB identity; one allowed field per unique source/DB identity.
- Expected old source value (including NULL versus false), proposed value, full
  evidence/rule/file fingerprints, reviewer decision and observation provenance.
- Expected manual state on every relevant cluster member and expected membership;
  any change, new override, identity mismatch or stale evidence refuses the row.
- Parking cost/type assertions and planned delivery facts retained for review;
  do not force unsupported facts into unrelated columns.

Rehearse the exact guarded transaction and rowcount assertions on a disposable copy.
Verify all unrelated tables/history/decisions, identity continuity and foreign keys.
Before a separately authorized production application: enter the installed
Maintenance Barrier, verify quiescence, make and verify a SQLite-aware backup,
recheck every expected-old/manual/identity guard, apply all-or-nothing with exact
rowcounts, and write a distinct factual-enrichment audit/provenance record. Create
**no notification events, price history, outbox rows or recommendations**. Refresh
only the affected derived state when the existing application requires it, using
unchanged scoring semantics; retain guards against representative/manual-owner
changes. Verify integrity and no unintended side effects, record the audit report,
then exit maintenance restoring the captured task policy. No Telegram, Shared Buyer
activation or Daily Top Picks activation belongs to enrichment application.

## Development validation

Worktree: `D:\Projects\krakow-property-radar\worktrees\enrichment-readiness`.
Branch: `feature/enrichment-readiness`, based on freshly fetched `origin/main`
`09ed3a55b2971a0f9fca1e5b8fdff00fd86fd5c7`. An isolated Python 3.14 environment
was created with `.[dev]`; no production environment or credentials were copied.
The 147-case readiness corpus passes (7.77s), including all six source adapters,
source-identity binding, malformed source files, structured HTML, manual/cluster
protection, deterministic ordering, constant query count, byte/logical immutability,
WAL reads and denied mutation SQL. Final full suite: **1,452 passed in 291.48s**.
`ruff check .`, `pip check`, working and staged `git diff --check` all pass.
Repeated CLI runs produced identical JSON bytes and matched the saved snapshot
report. The production worktree remained clean at its preflight revision; only
this feature branch is committed/pushed, with no merge or deployment.

Current delivery changes no scoring weights, thresholds, reject rules, benchmarks,
Top-20 policy or Telegram format/gates. Production SQLite, tasks, maintenance
sessions, workers and notifications were not operated on by this task.
