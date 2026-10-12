# krakow-property-radar

A local Python project for monitoring property listings from Polish real-estate portals, normalizing and filtering listings, scoring opportunities, tracking price history, deduplicating results, and delivering alerts.

## Current status

Missing facts can be reviewed offline with the explicit-database, read-only
[enrichment readiness command](docs/enrichment_readiness.md). It reports evidence
and conflicts for parking, construction year and condition without applying facts.

Telegram V2 preparation has a read-only, explicit-database preview and a future
launch runbook in [Telegram V2 launch readiness](docs/telegram_v2_launch_readiness.md).
The preview cannot send messages, delete history, or launch V2.

The project has a working Gmail alert pipeline with normalization, hard filtering, profile-relative opportunity scoring, SQLite persistence, event detection, and Telegram notifications. It uses received alert emails and does not scrape portals.

## Planned architecture

- `app/sources/`: independent adapters for property portals and official feeds
- `app/ingestion/`: compliant normalized input providers and ingestion orchestration
- `app/events/`: identity-safe listing change detection
- `app/database/`: SQLAlchemy persistence and price history
- `app/monitoring/`: ingestion, filtering, and persistence orchestration
- `app/normalize/`: conversion of source-specific data into a shared internal model
- `app/filters/`: configurable listing filters
- `app/scoring/`: opportunity scoring
- `app/deduplication/`: conservative cross-source duplicate assessment and clustering
- `app/database/`: SQLite persistence and price history
- `app/scheduler/`: recurring monitoring jobs
- `app/telegram/`: Telegram notifications
- `app/gmail/`: read-only Gmail OAuth, normalization, and email ingestion
- `config/`: non-secret project configuration
- `tests/`: automated tests

## Shared models and search criteria

`PropertyListing` is the portal-independent representation that future source adapters will produce. It validates normalized property, location, feature, seller, and timestamp data, and derives the PLN price per square metre from price and area.

The active `SearchProfile` is loaded and validated from `config/search_profile.yaml`. Change search criteria in that YAML file rather than hardcoding them in Python. The structure is designed so additional profile files can be introduced later; only one active profile is included now. Construction year and garden settings are preferences, while the required criteria remain explicit in the profile.

### Active search criteria

- Sale listings in Kraków or the surrounding 15 km search area
- Maximum price of 900,000 PLN and minimum area of 60 m²
- No room-count restriction
- Apartments and houses from the primary or secondary market
- Parking required
- Kraków, south/south-west areas, construction from around 2015, and gardens preferred

Kraków remains the preferred location. Outside-city listings are allowed into `REVIEW`, but the exact 15 km radius is not yet enforced because geospatial verification has not been implemented. A future scoring layer must require a meaningful value advantage before such listings are surfaced for notification; no arbitrary advantage threshold is currently assumed.

## Source and filtering pipeline

Every portal will implement `SourceAdapter` and must return normalized `PropertyListing` objects. This boundary keeps portal-specific response formats out of filtering and other application components. `MockSourceAdapter` supplies deterministic local examples while no real portal integration exists.

`HardFilterEngine` compares normalized listings with the active profile and returns a structured `MATCH`, `REJECT`, or `REVIEW` result with human-readable reasons. A listing with explicitly unavailable required parking is rejected; unknown parking produces `REVIEW` unless another hard rule rejects the listing. An allowed outside-city listing also produces `REVIEW` until its distance can be verified. The minimum price, room count, preferred areas, construction year, and garden are not hard rejection rules in the active profile.

The planned processing flow is:

```text
Ingestion provider
    -> normalized PropertyListing
    -> HardFilterEngine
    -> opportunity scoring for MATCH / REVIEW
    -> SQLite persistence and shortlist metadata
    -> event detection (NEW / PRICE_DROP / PRICE_INCREASE / UNCHANGED)
    -> Telegram notification policy
```

Ingestion providers expose normalized listings only. The fixture provider supports
deterministic local development without networking. Event detection compares
`(source, source_listing_id)` so each portal's price history remains independent.
An additional conservative clustering layer can associate probable cross-portal copies
without replacing those source identities. Source access rules are documented in
`docs/source_policy.md`.

## Opportunity score and shortlist

The deterministic 0–100 opportunity score is a search-priority score based on the active user profile, not a professional property valuation. It rewards budget headroom, useful area with diminishing returns, preferred Kraków areas, property parking, outdoor space, completed construction age, and explicitly normalized condition. Required parking that is unknown or unaffordable remains reviewable but cannot be shortlisted. Developer standard carries a finishing penalty and never receives a move-in-ready benefit. See [scoring calibration](docs/scoring_calibration.md) for weights and paid-parking semantics.

The score tiers are:

- `HIGHLY_RECOMMENDED`: 80–100
- `WORTH_REVIEWING`: 65–79
- `NORMAL`: 0–64

Scores of 65 or higher are shortlisted. Outside-Kraków listings retain a value-verification caution and need several independent, verified profile advantages to reach the top tier; size alone cannot do so. There is currently no neighborhood benchmark database, so the score never claims that a listing is below market, a bargain, or an investment opportunity. A future benchmark component can add evidence-based market comparison without changing the current factual signals.

Show current shortlisted listings without network access or writes:

```powershell
.\.venv\Scripts\python.exe -m app.monitoring.shortlist --limit 20 --min-score 65
```

Safely score or refresh all existing persisted listings without Gmail access, listing events, or Telegram delivery:

```powershell
.\.venv\Scripts\python.exe -m app.monitoring.rescore
```

## Local persistence

### Buyer follow-up

Shared buyer mode separates personal Interested/Reject/Need info choices from shared
contact and viewing progress. See [configuration, migration and decision reports](docs/shared_buyer_mode.md).
After the explicit migration, personal changes require a buyer identity; the legacy
global personal commands shown below apply only to databases not yet migrated.

Buyer recommendation class and manual follow-up are deliberately separate. The
shortlist remains profile-ranked, while buyer-owned state records what happened after
discovery: `NEW`, `NEEDS_INFO`, `CONTACTED`, `VIEWING_BOOKED`, `VIEWED`, `FAVORITE`,
or `REJECTED`. Default `NEW` is presentation-only and does not create a database row.

Read-only commands use the existing local inventory and never send Telegram messages:

```powershell
.\.venv\Scripts\python.exe -m app.monitoring.followup list
.\.venv\Scripts\python.exe -m app.monitoring.followup show 65
.\.venv\Scripts\python.exe -m app.monitoring.shortlist --status FAVORITE
.\.venv\Scripts\python.exe -m app.monitoring.shortlist --include-rejected
```

The following commands intentionally mutate only local buyer follow-up data:

```powershell
.\.venv\Scripts\python.exe -m app.monitoring.followup set-status 65 CONTACTED
.\.venv\Scripts\python.exe -m app.monitoring.followup note 65 "Asked whether parking is included in price."
.\.venv\Scripts\python.exe -m app.monitoring.followup book-viewing 65 "2026-09-21 18:30"
.\.venv\Scripts\python.exe -m app.monitoring.followup reject 65 "Too far from preferred area"
```

`REJECTED` candidates are hidden from the normal shortlist but remain in local history;
use `--include-rejected` to show them. `FAVORITE` and `VIEWING_BOOKED` stay prominent
in shortlist presentation without changing their opportunity or buyer-ranking scores.
Confirmed duplicate clusters share one follow-up record through their deterministic
representative; `POSSIBLE` duplicates remain independent. Notes are append-only,
preserved exactly as entered, and are never translated, scored, or sent to external
services. Reopening a rejected candidate requires the explicit `--force` flag.

### Post-viewing decision memory

Structured viewing impressions are deliberately separate from portal-provided listing
facts and automated buyer-fit scores. After changing a property to `VIEWED` or
`FAVORITE`, record only the impressions you actually observed; partial updates retain
previous fields. A booked viewing is not treated as an observation.

```powershell
.\.venv\Scripts\python.exe -m app.monitoring.viewing set 65 --overall GOOD --condition AVERAGE --noise ACCEPTABLE --light GOOD --layout AVERAGE --renovation MINOR
.\.venv\Scripts\python.exe -m app.monitoring.viewing show 65
.\.venv\Scripts\python.exe -m app.monitoring.favorites
```

`app.monitoring.favorites` and `app.monitoring.compare_properties` show listing
evidence, manual observations, follow-up state, and notes side by side. They do not
select a winner or change the original ranking. Confirmed duplicates share one
evaluation through their shared follow-up identity; `POSSIBLE` duplicates do not.

### Historical inventory and Top Picks

Pre-existing inventory can be loaded from an authorized JSON or CSV export without
visiting portal webpages:

```powershell
.\.venv\Scripts\python.exe -m app.monitoring.import_inventory --file .\my_inventory.csv
.\.venv\Scripts\python.exe -m app.monitoring.inventory_status
```

The import is source-neutral: every row is validated as the same `PropertyListing` used
by email monitoring, then passes through the existing hard filter, opportunity scorer,
SQLite persistence, shortlist metadata, and Top Picks selection. It creates no listing
events, price history, recommendations, Telegram messages, or DeepL requests. Reimporting
the same `(source, source_listing_id)` updates the snapshot only when its `last_seen_at`
is at least as recent, so the operation is idempotent.

### Manual saved-HTML inventory backfill

For current market coverage, save search-result HTML pages manually under the ignored
`data/manual_inventory/<source>/` folders. The backfill reads only those explicit local
files: it never downloads pages, follows tracking URLs, or treats import as a `NEW`
alert. Each accepted card uses the same normalization, filter, score, persistence,
deduplication, benchmark, and buyer-ranking pipeline as email inventory, but creates no
Telegram outbox intent or translation request. Re-importing unchanged pages is safe.

Otodom, OLX, Morizon, Gratka, and Nieruchomości Online apartment/house result snapshots
have dedicated local parsers.
Morizon house support is verified on the manually saved one-page search snapshot. Morizon seeds
preserve all existing facts and prices on matched records rather than replacing richer
inventory with sparse cards. Only observation timestamps may advance.
`domiporta` supports mixed manually saved apartment and house result pages. See
[Domiporta local HTML audit](docs/domiporta-local-html.md) for URL identity,
field validation, access scope, and the complete 17-file snapshot audit.
For an isolated audit that never opens a database, use
`python -m app.inventory.backfill --source domiporta --path data/manual_inventory/domiporta --dry-run --skip-db-comparison`.

```powershell
.\.venv\Scripts\python.exe -m app.inventory.backfill --source otodom --path .\data\manual_inventory\otodom
.\.venv\Scripts\python.exe -m app.inventory.backfill --all
.\.venv\Scripts\python.exe -m app.inventory.backfill --source otodom --preview
.\.venv\Scripts\python.exe -m app.inventory.backfill --source morizon --path .\data\manual_inventory\morizon --dry-run
.\.venv\Scripts\python.exe -m app.inventory.backfill --source gratka --path .\data\manual_inventory\gratka --dry-run
.\.venv\Scripts\python.exe -m app.inventory.backfill --source nieruchomosci_online --path .\data\manual_inventory\nieruchomosci_online --dry-run
.\.venv\Scripts\python.exe -m app.inventory.backfill_report
.\.venv\Scripts\python.exe -m app.monitoring.shortlist --limit 20
.\.venv\Scripts\python.exe -m app.monitoring.buyer_ranking --limit 30
```

`last_seen_at` is the time of the local import. Older inventory remains stored for
comparison but its availability is unverified; nothing is deleted automatically.

Morizon access/compliance: the adapter only reads HTML saved manually by the user.
It makes no website requests, follows no links, and performs no browser automation.
`--dry-run` parses locally and compares source identities through SQLite `mode=ro`;
it never initializes a database or imports records. Review its mismatches/skips before
any separately authorized production import. Normal and promoted cards share the
observed result-card selectors; navigation and cards outside the result section are ignored.
The one-page house snapshot has no pagination: its house-search heading and breadcrumb
identify the result section, while the validated `sprzedaz-dom-` offer path determines
each card's type. Explicit house usable-area contradictions are skipped for review.
The read-only audit flags identity/type conflicts against existing records and between
snapshots, returning a nonzero status without importing anything.

Gratka access/compliance: only HTML saved manually by the user is read. The adapter
does not request websites, follow links, or automate a browser. Normal and promoted
cards share the observed DOM selectors; the numeric `/ob/<id>` offer identity matches
the Gmail parser. Only `/ob/<id>` offers can seed inventory. Valid `/oi/<id>` URLs
are skipped as `unsupported_gratka_offer_identity`: their individual-property semantics
are unproven, and the existing Gmail parser does not support them. URL/token utilities
remain available for diagnostics only. Opaque trackers and paths
without a provable offer token are skipped. No URL is guessed from a title or price.
Matched inventory uses preserve-existing protection. Use `--dry-run` to inspect skips,
numeric identities and type conflicts through SQLite `mode=ro` before any separately
authorized import. Missing prices and explicit room/usable-area contradictions are skipped.

Nieruchomości Online access/compliance: the adapter reads only user-saved local HTML.
It makes no website requests and never follows redirects or decodes obfuscated links.
The verified `#main-sub > section.tiles > #tilesWrapper` result region contains
individual `div.tile.tile-tile[data-id]` cards. Promoted and investment-strip cards
use the same fields; a concrete `nowe-mieszkanie/.../<id>.html` unit link is supported.
Explicitly archival cards are counted and skipped even if core facts survive.
Direct HTTPS property URLs on the portal's host or locality subdomains supply the
same numeric identity as Gmail. Credentials, explicit ports, deceptive hosts,
unrelated paths and opaque wrappers are rejected. Page headings and offer types must
agree; marker/URL identity contradictions and core-field conflicts are reported.
Nearby parking copy is not confirmation. Missing optional facts remain unknown,
and matched records preserve existing facts and prices. `--dry-run` opens production
SQLite only with `mode=ro`; importing requires separate authorization.

JSON accepts either a list of flat objects, `{"listings": [...]}`, or rows shaped as
`{"first_seen_at": "...", "last_seen_at": "...", "listing": {...}}`. CSV uses one
flat row per listing. The legacy `observed_at` field is accepted as an alias for
`last_seen_at`. See
`examples/inventory_import.example.csv` for fake data. Required import fields are:

- `last_seen_at` (or `observed_at`): ISO-8601 timestamp with an offset; this is evidence
  of when the export most recently saw the listing and controls Top Picks recency
- `source`, `source_listing_id`, `url`, `title`
- `transaction_type`, `property_type`, `market_type`
- `price_pln`, `area_m2`, `rooms`, `city`

`first_seen_at` is optional and defaults to `last_seen_at`; when supplied, it must not
be later. All other normalized `PropertyListing` fields are optional, including district,
neighbourhood, coordinates, construction year, condition, parking, garden, balcony,
terrace, description, seller type, and publication time. CSV numbers and booleans use
JSON-style values such as `78.5`, `true`, `false`, or `null`.

Rows first created by this command are marked `SEEDED`; rows seen through Gmail or live
monitoring are marked `MONITORED`. A later monitored observation upgrades a seeded row,
while a seed import never downgrades monitored evidence. Existing rows from before this
metadata was introduced migrate conservatively to `MONITORED`. Neither label proves that
the listing is currently live.

Saved-search email history cannot reliably recover every listing that was already present
before the alerts were activated. Complete initial inventory therefore requires a
user-authorized CSV/JSON export, explicitly supplied normalized records, or a documented
official portal API/feed. Such feeds can construct the same `InventorySeed` objects and
reuse `InventoryService`; filtering, scoring, shortlist, and Top Picks need no changes.
The application never silently falls back to scraping portal search results.

#### Importing manually saved Otodom result pages

Otodom search results can also be seeded from HTML files that the user saves manually:

1. Open the Otodom result page in your normal browser.
2. Save the page locally as HTML.
3. Save each additional result page separately when pagination is present.
4. Put the files under the ignored `data/inventory/otodom/` directory.
5. Preview the local parse without database writes:

```powershell
.\.venv\Scripts\python.exe -m app.monitoring.import_otodom_html `
    --directory .\data\inventory\otodom `
    --preview
```

6. Import the visible cards, then inspect inventory and Top Picks:

```powershell
.\.venv\Scripts\python.exe -m app.monitoring.import_otodom_html `
    --directory .\data\inventory\otodom
.\.venv\Scripts\python.exe -m app.monitoring.inventory_status
.\.venv\Scripts\python.exe -m app.monitoring.top_picks --limit 10
```

Multiple explicit files are also supported by repeating `--file`. Parsing reads local
UTF-8 HTML only. It makes no HTTP requests, does not open card URLs, does not resolve
tracking links, and does not discover or crawl pagination.

The adapter reads result cards marked by Otodom-style `data-cy="listing-item"` or
`data-testid="listing-item"` attributes, with an `article` fallback. It uses explicit
card links, headings, location labels, visible price/area/room text, card data attributes,
and page title/H1 metadata. A canonical card/data ID or `-ID....html` URL suffix is the
preferred identity; otherwise the same price-independent fallback used for Otodom email
alerts is applied. Duplicate identities across saved pages are merged before import.

Property type and sale context must be explicit in the saved page metadata. If a saved
page omits that context, pass `--property-type apartment|house --transaction-type sale`.
Market type is retained only from an explicit card attribute. Parking, garden, balcony,
terrace, construction year, and condition remain unknown when cards do not provide
normalized fields. The importer cannot recover listings omitted by the saved page, data
loaded only after saving, detail-page-only attributes, or current availability.

Import user-authorized Gmail alert history and preview recent candidates:

```powershell
.\.venv\Scripts\python.exe -m app.monitoring.backfill
.\.venv\Scripts\python.exe -m app.monitoring.top_picks --limit 5
```

Access/compliance: backfill uses the existing official Gmail API with `gmail.readonly`
and registered email parsers. It never requests portal pages or follows tracking links.
The default search is `in:anywhere from:(zapisane-wyszukiwania@alerts.otodom.pl)` with
pagination and no age cutoff. Parser `can_parse()` excludes unrelated account emails.
Future registered parsers can be used with a broader authorized `--query`; there are
no placeholder parsers or scraping fallbacks.

Emails are sorted chronologically using their normalized email date. Missing/future
dates are skipped. Each imported message and its inventory writes commit together in
an additive `backfill_receipts` table, so retries cannot replay price transitions.
Older observations can extend first-seen dates but never overwrite newer stored data.
Price history before an already persisted latest observation is not reconstructed;
existing price history and translations are preserved. Backfill creates no notification
events, recommendation records, Telegram messages, or DeepL requests.

Top Picks re-evaluates current hard filters and the existing opportunity scorer. Absolute
recommendations still require score >=65. If fewer than the requested limit qualify,
BEST_AVAILABLE may fill remaining positions from recent, non-rejected listings at or
above its configured floor. This relative category means only “one of the strongest
currently known candidates given the available data”; it is not a bargain, market-value,
or investment claim. The absolute score and tier thresholds are unchanged.

Ranking keeps opportunity score primary, then uses metadata completeness, MATCH before
REVIEW, Kraków before outside-city listings, known preferred districts, recency, and source identity as
tie-breakers. Conservative recommendation-level fingerprints prevent nearly identical
property facts and locations from appearing side by side, without merging their database
records or canonical portal identities. Within one selection run, a second score-75+
`POSSIBLE` match is skipped and the next distinct candidate may fill the slot. This
presentation guard creates no confirmed cluster and persists no duplicate relationship.
Relative rank refers only to recent, non-rejected
local inventory. This is known/recently seen inventory, not proof of current portal
availability. Stale listings remain stored. Historical
poll-time last-seen values from before this feature remain as recorded; new Gmail
observations use email timestamps so rereading an old message does not refresh recency.

Top Picks can be inspected for one property type at a time:

```powershell
.\.venv\Scripts\python.exe -m app.monitoring.top_picks --property-type apartment --limit 3
.\.venv\Scripts\python.exe -m app.monitoring.top_picks --property-type house --limit 3
```

Daily balanced selection independently takes up to three apartments and three houses:

```powershell
.\.venv\Scripts\python.exe -m app.monitoring.top_picks --daily-balanced --apartments 3 --houses 3
```

There is no cross-filling when one category has fewer eligible listings. Separating the
categories prevents larger, less expensive houses from occupying every daily position
solely through area and budget advantages. The Opportunity Score formula, absolute tier
thresholds, BEST_AVAILABLE floor, ranking policy, and recommendation history are the
same within both categories.

Optional environment settings (positive integers):

```dotenv
TOP_PICKS_MAX_AGE_DAYS=30
TOP_PICKS_RESEND_SCORE_DELTA=10
TOP_PICKS_COOLDOWN_DAYS=14
TOP_PICKS_BEST_AVAILABLE_MIN_SCORE=30
```

Preview is read-only and never calls Telegram or DeepL. It excludes already delivered
candidates until price decreases, score rises by the configured delta, the tier upgrades
to HIGHLY_RECOMMENDED, a useful feature becomes confirmed, or an applicable cooldown
expires. BEST_AVAILABLE deliveries use the same history and become cooldown-eligible;
absolute cooldown behavior remains restricted to scores >=80. Cautions and cached
Turkish titles are retained.

Explicit delivery, when desired:

```powershell
.\.venv\Scripts\python.exe -m app.monitoring.top_picks --send --limit 5
```

Delivery stores snapshots in the separate additive `recommendations` table only after
Telegram succeeds. Normal eligible alerts also record shortlisted deliveries, preventing
an immediate dedicated Top Pick repeat. Only the small send batch may request missing
Turkish translations.
The send command shares the Windows launcher's exclusive lock file to avoid overlapping
scheduled runs. Run direct Python monitoring commands sequentially. As with any remote
send followed by a local commit, a crash between delivery and recording can require
manual reconciliation; Telegram provides no transactional delivery acknowledgment.

Daily Top Picks can run independently from live monitoring through the dedicated Windows
launcher and task documented below. The existing ten-minute alert schedule remains
independent and unchanged.

The default local database is `data/property_radar.db`; SQLite database, journal, and WAL files are ignored by Git. Database creation is explicit: create an engine with `create_database_engine()`, call `initialize_database(engine)`, then construct a SQLAlchemy `sessionmaker` and `ListingRepository`.

## Cross-source duplicate clusters

Normalized source records remain separate so their URLs, portal identities, observation
history, and price changes are preserved. A conservative, explainable cluster associates
records only when structured evidence strongly indicates the same physical property.
Property type, city, area, and room conflicts prevent matching; price or area alone is
never sufficient. Unknown data is not treated as contradictory data. Probable matches
require an additional strong signal such as floor, construction year, district, street,
or another independently matching normalized property detail. Exact price is supporting
evidence only: nearby new-build units can share price, area, rooms, city, and type.

For live ingestion, a second source record that unambiguously joins an existing property
cluster does not produce another `NEW` alert. A later real `PRICE_DROP` for that source
record remains eligible under the normal notification policy. Top Picks and Market
Benchmark use one deterministic cluster representative: the most complete record, then
the most recently seen, then the lowest stable database ID. This does not alter scoring,
ranking, or the underlying source records.

Audit persisted clusters or preview a deterministic rebuild without database writes:

```powershell
.\.venv\Scripts\python.exe -m app.monitoring.duplicate_clusters
.\.venv\Scripts\python.exe -m app.monitoring.duplicate_clusters --listing-id 13
.\.venv\Scripts\python.exe -m app.monitoring.duplicate_clusters --rebuild
```

Persisting a rebuild is deliberately explicit:

```powershell
.\.venv\Scripts\python.exe -m app.monitoring.duplicate_clusters --rebuild --apply
```

The clustering result is probabilistic, not proof that two advertisements describe the
same property. Review the recorded match type, score, and evidence when auditing a
cluster. The rebuild changes only derived cluster membership and never merges or deletes
listing rows, creates listing events, or sends notifications.

`POSSIBLE` pairs are deliberately not confirmed clusters. They are read-only review
candidates that have useful structured similarity but lack sufficient independent
identity evidence. They never affect Telegram notifications, automatic cluster
membership, or the primary raw benchmark. Explicit analytical sensitivity and Top Picks
presentation guards may use them transiently without persistence.

Inspect them locally with:

```powershell
.\.venv\Scripts\python.exe -m app.monitoring.duplicate_clusters --possible
.\.venv\Scripts\python.exe -m app.monitoring.duplicate_clusters --possible --limit 20 --min-score 60
.\.venv\Scripts\python.exe -m app.monitoring.duplicate_clusters --possible --listing-id 46
.\.venv\Scripts\python.exe -m app.monitoring.duplicate_clusters --possible --json
```

The output calls its numeric value a similarity score, not a probability. It is computed
on demand from the existing matcher and is read-only; it neither persists candidate pairs
nor applies a cluster rebuild.

Confirmed clusters can be audited against the current matcher after matching rules change:

```powershell
.\.venv\Scripts\python.exe -m app.monitoring.duplicate_clusters --audit-confirmed
.\.venv\Scripts\python.exe -m app.monitoring.duplicate_clusters --audit-confirmed --json
.\.venv\Scripts\python.exe -m app.monitoring.duplicate_clusters --rebuild
```

A confirmed multi-member cluster is `VALID` only when every member pair remains
auto-clusterable under the current complete-link rules; otherwise it is `STALE`. The
rebuild command is a read-only reconciliation plan by default. Only `--rebuild --apply`
updates derived cluster tables, atomically; source listings, URLs, identities, and price
history are never changed. Exact membership groups retain their existing cluster IDs where
possible. Singleton cluster rows remain part of the current assignment architecture.

## Known inventory market benchmark

The read-only Market Benchmark command compares price per square metre only against
recently seen listings already stored in the local inventory:

```powershell
.\.venv\Scripts\python.exe -m app.monitoring.market_benchmark
.\.venv\Scripts\python.exe -m app.monitoring.market_benchmark --property-type apartment --district "Dębniki"
.\.venv\Scripts\python.exe -m app.monitoring.market_benchmark --listing-id 13
.\.venv\Scripts\python.exe -m app.monitoring.market_benchmark --duplicate-sensitivity
```

The default raw known-inventory benchmark remains primary and unchanged. The explicit
duplicate-sensitivity option adds a second labeled analytical view. It temporarily keeps
one representative from each complete-link-compatible, score-75+ `POSSIBLE` group. This
is a portal-duplication sensitivity estimate, not confirmed identity, a corrected market
value, or valuation truth; it does not persist anything.

Apartments and houses are never mixed. For one listing, the benchmark hierarchy is its
Kraków district, Kraków city, an outside-Kraków locality, and finally the same property
type across all recent known inventory. A district or outside locality requires five
observations and the city benchmark requires eight; insufficient segments fall back to
the next valid level. Output always identifies scope, sample size, quartiles, and possible
IQR outliers. The full valid sample is retained for the primary median.

Evidence quality describes dataset coverage, not investment quality: a district/locality
sample of at least 15 is `HIGH`; a district/locality sample of at least 5 or city sample
of at least 15 is `MEDIUM`; all broader or smaller fallbacks are `LOW`. A listing within
±5% of its benchmark median is `NEAR_KNOWN_MEDIAN`; other neutral labels indicate only
that it is higher or lower than that local-inventory median.

Optional settings:

```dotenv
MARKET_BENCHMARK_MIN_DISTRICT_SAMPLE=5
MARKET_BENCHMARK_MIN_CITY_SAMPLE=8
MARKET_BENCHMARK_MAX_AGE_DAYS=30
```

This analysis is not an appraisal, professional valuation, complete Kraków market
dataset, proof of current availability, or evidence that a property is undervalued.
Its statistics must be described only as known-inventory comparisons.

Each stored listing keeps its original `first_seen_at` and updates `last_seen_at` on every accepted observation. The latest normalized fields are retained. A `price_history` row is added only when the integer PLN price changes; unchanged observations do not duplicate history. The monitoring service persists `MATCH` and `REVIEW` listings while reporting rejected listings as skipped.

## Telegram notifications

Polish property-title translation uses a small deterministic real-estate glossary before
the configured translation provider is called. Ambiguous abbreviations such as `MP` are
protected as parking-space terminology, while the original Polish title remains
authoritative. A local, network-free preview is available with:

```powershell
.\.venv\Scripts\python.exe -m app.translation.preview_title "Dwupoziomowe | Z ogrodem | 2 km od Krakowa | 2 MP"
```

Telegram delivery is outbound for notifications; a separately started, private local
control worker handles authenticated inbound follow-up callbacks. `NEW` and `PRICE_DROP` events may notify when
their filter decision is `MATCH` or `REVIEW` and the buyer-fit class is
`STRONG_CANDIDATE` or `WORTH_REVIEWING`. `LOW_PRIORITY` observations still persist,
retain price history, participate in duplicate detection, and remain visible in the
read-only buyer-ranking report, but create no immediate Telegram outbox intent. Rejected
listings, unchanged prices, price increases, and missing events remain silent. Existing
pending outbox rows are retried unchanged; delivered rows remain idempotent.

### Optional Polish-to-Turkish title translation

The original Polish portal title remains authoritative and is never replaced. For an eligible `NEW` or `PRICE_DROP` notification, the application can add a separately stored Turkish title beneath it. Translation does not affect listing identity, filtering, scoring, persistence events, or notification eligibility.

The supported production provider is the official DeepL API. Configure it only through ignored local environment settings or `.env`:

```dotenv
TRANSLATION_PROVIDER=deepl
DEEPL_API_KEY=<your-key>
# Optional for DeepL Pro or another official DeepL API base URL:
DEEPL_API_URL=https://api-free.deepl.com
```

Never commit the key or a populated `.env`. If the provider or key is absent, translation is disabled gracefully and Polish-only notifications continue. Provider failures are logged as sanitized warnings and do not prevent persistence, event detection, or Telegram delivery.

Successful translations are cached in SQLite with the exact original title. An unchanged title reuses its cached Turkish text; a changed Polish title is translated again and cannot reuse a stale translation. Rejected, unchanged, and price-increase listings do not make translation calls solely for Telegram. Read-only shortlist output may display an existing cached translation but never requests one.

Preview the bilingual layout locally with fake text and no provider call, event mutation, or Telegram delivery:

```powershell
.\.venv\Scripts\python.exe -m app.telegram.preview --translated-title-tr "Bahçeli modern daire"
```

Preview both supported alert formats locally with no credentials and no network calls:

```powershell
.\.venv\Scripts\python.exe -m app.telegram.preview
```

Preview currently persisted listings with current filter reasons, still without sending:

```powershell
.\.venv\Scripts\python.exe -m app.telegram.preview --persisted
```

Future live delivery requires `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`. Store them in local environment variables or `.env`; never commit `.env`. Live connectivity is an explicit manual action through `python -m app.telegram.test_connection` and never runs automatically.

### Private Telegram follow-up controls

Property notifications for persisted `NEW` and `PRICE_DROP` listings include compact
inline controls for the existing buyer workflow: **Needs info**, **Contacted**,
**Viewing**, **Favorite**, and **Reject**. The callback contains only a compact local
listing ID and action (for example `fu:65:CONTACTED`); the server resolves confirmed
duplicate clusters through the existing follow-up service. `POSSIBLE` duplicates remain
independent. Personal choices update only the acting authorized buyer. A refresh shows
each active buyer's choice and shared interest alongside the shared operational status.
Personal rejection does not hide another buyer's interest; either buyer can revise their choice.

Inbound controls are handled by one separate local long-polling worker, not the
10-minute Gmail runner. Configure authorized IDs only in ignored local settings. The
legacy single ID remains supported; multi-user setup uses:

```dotenv
TELEGRAM_ALLOWED_USER_IDS=<first-user-id>,<second-user-id>
TELEGRAM_PRIMARY_BUYER_ID=<original-buyer-id>
```

Run the [explicit legacy migration](docs/shared_buyer_mode.md#deterministic-compatibility-and-migration)
before starting Shared Buyer controls. With only `TELEGRAM_ALLOWED_USER_ID` and no
migration receipt, controls and delivered keyboards retain the original single-user
follow-up behavior; additional buyer settings are not required. Start the worker
manually when production Telegram control is intended:

```powershell
.\.venv\Scripts\python.exe -m app.telegram.control_runner
```

Its safe diagnostic mode performs no Telegram API call and consumes no updates:

```powershell
.\.venv\Scripts\python.exe -m app.telegram.control_runner --dry-run
```

Only configured users can change local follow-up state or their own decisions. `/shortlist`
shows the acting buyer's interested properties, `/shared` requires all active buyers to
be interested, and `/decisions <listing-id>` shows everyone's choices. Unauthorized callbacks
are acknowledged without revealing property data and do not write the database. The
worker persists its last processed Telegram update ID in SQLite, making restart/retry
safe. Do not run another `getUpdates` diagnostic or worker while this worker is active:
Telegram long polling must have one consumer.

Send `/top20` to browse the current calibrated recommendations in one editable
message. Previous / Next navigate; Refresh reads current buyer and household state.
The three action rows retain independent personal choices and shared household
progress. [Telegram V2 usage and delivery](docs/telegram_v2.md) explains the cards,
snapshots and offline report command. Daily Top Picks can remain disabled.

The Viewing button never invents an appointment. Send the explicit command in the
authorized chat instead:

```text
/viewing 65 2026-09-21 18:30
```

This delegates to the existing `book-viewing` behavior and interprets the input in
`Europe/Warsaw` time. Commands are deliberately limited; buyer shortlist and full CLI
operations remain local commands.

For unattended Windows use, the launcher uses the project virtual environment directly,
forces UTF-8 for console/log capture, appends to `logs\telegram_control.log`, and holds
an exclusive `logs\telegram_control.lock` while the worker is alive:

```powershell
powershell -NoProfile -NonInteractive -ExecutionPolicy Bypass -File .\scripts\run_telegram_control.ps1
```

Do not register it automatically. To create the recommended per-user logon task after
review, run the following in PowerShell from the project root:

```powershell
$taskName = "Krakow Property Radar - Telegram Control"
$scriptPath = (Resolve-Path ".\scripts\run_telegram_control.ps1").Path
$action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -NonInteractive -ExecutionPolicy Bypass -File `"$scriptPath`""
$trigger = New-ScheduledTaskTrigger -AtLogOn
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Settings $settings -Description "Local Telegram buyer follow-up controls" -Force
```

The task asks Task Scheduler to retry up to three failures at one-minute intervals. The
launcher does not depend on an activated virtual environment or an interactive console
code page, and it never logs tokens.

## Gmail alert ingestion

The email foundation uses the official Gmail API with an OAuth Desktop App and exactly the `gmail.readonly` scope. OAuth client credentials belong at `secrets/gmail_credentials.json`; the reusable user token is stored at `secrets/gmail_token.json`. The entire `secrets/` directory and fallback root-level Gmail credential/token filenames are ignored by Git.

The email processing boundary is:

```text
Gmail API
    -> NormalizedEmail
    -> independent portal email parser
    -> PropertyListing
    -> hard filtering / persistence / Telegram
```

No portal-specific email parser is implemented yet. Gmail access never marks messages as read, changes labels, archives, deletes, or sends mail.

Run the explicit connection check or a limited metadata-only search with:

```powershell
.\.venv\Scripts\python.exe -m app.gmail.test_connection
.\.venv\Scripts\python.exe -m app.gmail.preview --query "newer_than:7d" --max-results 5
```

Both commands may start OAuth and access Gmail, so they run only when invoked manually. The preview prints sender, subject, date, and message ID—not message bodies or tokens.

For developer debugging of one known message, inspect its complete normalized metadata and bodies with:

```powershell
.\.venv\Scripts\python.exe -m app.gmail.inspect_message --message-id 1a0af088e0bb11e5
```

This is a read-only diagnostic utility for studying email structure, not the production ingestion path. It prints full plain-text and raw HTML bodies locally but does not execute HTML, fetch remote resources, follow links, download attachments, or modify Gmail state.

Supported authorized Gmail alert sources are Otodom, Gratka, Morizon, and
Nieruchomosci-online. Their source-specific parsers operate only on received email HTML;
they never scrape portal pages, follow tracking redirects, or make listing requests.
Where a tracking URL embeds a canonical target, it is decoded locally and tracking query
parameters are removed. Stable same-source IDs come from each canonical target; unknown
metadata remains unknown and incomplete cards are not fabricated into listings. OLX and
Domiporta are not active Gmail sources yet.

Otodom saved-search alerts can be parsed from already-received Gmail content without visiting Otodom pages or resolving tracking links. Preview only the resulting normalized listings with:

```powershell
.\.venv\Scripts\python.exe -m app.gmail.preview_parse --message-id <MESSAGE_ID>
```

The preview routes to the registered source parser and is read-only: it does not persist,
send Telegram, or invoke translation. The Otodom parser supports apartment and house
sale-alert subjects and leaves unavailable features unknown. Until a canonical listing ID
is available safely, identity uses a SHA-256 fallback derived from property type, title,
raw email location, area, and rooms; price, Gmail identity, and tracking URL are deliberately excluded.

## Gmail monitoring runner

Run the complete Gmail-to-filter pipeline without database writes or Telegram delivery first:

```powershell
.\.venv\Scripts\python.exe -m app.monitoring.gmail_runner --dry-run
```

Dry-run reads Gmail using the existing read-only scope and evaluates the same parser,
normalizer, hard-filter, scorer, event detector, confirmed-cluster matcher, and Telegram
notification policy used by production. For every listing it prints normalized facts,
filter and score explanations, the simulated same-source event, confirmed/POSSIBLE
duplicate context, and one of `WOULD_SEND`, `WOULD_RETRY`, `WOULD_SUPPRESS_LOW_PRIORITY`,
`WOULD_SUPPRESS_DUPLICATE`, or `SILENT` with the exact reason.

The SQLite database is opened in read-only mode. Dry-run does not write listings, price
history, clusters, translations, or timestamps; does not instantiate the Telegram or
translation services; and therefore neither sends Telegram nor calls DeepL. A missing
database is supported, but events are then reported as `UNKNOWN-IN-DRY-RUN`.

Override the read-only Gmail search query when needed:

```powershell
.\.venv\Scripts\python.exe -m app.monitoring.gmail_runner --dry-run --query "in:anywhere newer_than:1d from:(zapisane-wyszukiwania@alerts.otodom.pl)"
```

An explicit production run is:

```powershell
.\.venv\Scripts\python.exe -m app.monitoring.gmail_runner
```

Production mode may write accepted observations to SQLite and send Telegram messages according to the existing notification policy. Gmail remains read-only in both modes. Repeated messages are made safe by stable listing identity plus persisted event detection, not by modifying Gmail.

Notifiable `NEW` and `PRICE_DROP` messages use a durable SQLite outbox. The rendered
notification is stored before the delivery attempt; successful delivery marks it
`DELIVERED`, while a transport or Telegram API failure leaves it `PENDING` with attempt
metadata for the next scheduled run. An `UNCHANGED` observation never creates a new
intent, but does not prevent an earlier pending notification from being retried. Delivered
event keys are idempotent and are not sent again. Dry-run reads pending state only and
reports `WOULD_RETRY` without changing attempt counters.

Very long opaque Otodom tracking URLs are retained in inventory but omitted from Telegram
HTML to keep payloads compact. The system does not follow the tracking redirect or invent
a canonical target.

Before enabling a real send, run the dry-run twice and confirm that its counts, simulated
events, and notification actions are identical. The scheduled launcher supports the same
safe check:

```powershell
.\scripts\run_property_radar.ps1 -DryRun
```

The launcher uses the project virtual environment directly, takes an exclusive lock to
skip overlapping runs, writes UTF-8 stdout/stderr to `logs/property_radar.log`, and
propagates runner failures with a non-zero exit code.

## Windows Task Scheduler

For production status, maintenance sessions, restart barriers, and verification, see
[Windows production maintenance](docs/production_maintenance.md). The maintenance
commands default to dry-run for every mutation and never rewrite task definitions.
`enter` preserves original task policy, blocks launcher restarts, and verifies
writer quiescence; `exit` requires a session ID and declared completion of DB work.
Daily Top Picks stays disabled. SAFE requires the full barrier contract and
does not reserve exclusive access against arbitrary external SQLite clients.

Two independent scheduled jobs are supported:

- `Krakow Property Radar` runs every 10 minutes and processes live Gmail observations
  for `NEW` and `PRICE_DROP` notifications.
- `Krakow Property Radar - Daily Top Picks` runs daily at 18:30 local Windows time and
  may deliver up to three apartments plus three houses as Top Picks or BEST_AVAILABLE
  candidates. Recommendation-history deduplication and resend rules apply independently
  to each selection.

### Daily Top Picks task

Preview the selection without Telegram delivery or database writes:

```powershell
.\scripts\run_daily_top_picks.ps1 -DryRun
```

Manually run production delivery only when sending is intended:

```powershell
.\scripts\run_daily_top_picks.ps1
```

Install or update only the daily task for the current logged-on Windows user:

```powershell
.\scripts\install_daily_top_picks_task.ps1
```

The installer uses an absolute launcher path, a daily 18:30 trigger,
`StartWhenAvailable`, no execution-time cutoff, and the `IgnoreNew` multiple-instance
policy. The launcher appends to `logs\daily_top_picks.log` and holds its own exclusive
`logs\daily_top_picks.lock`; it does not reuse the live monitoring lock. The launcher
sets Python and Windows PowerShell 5.1 native-process output to UTF-8 and writes every
new log line with an explicit UTF-8 encoder, independent of the active console code page.

Inspect the daily task:

```powershell
Get-ScheduledTask -TaskName "Krakow Property Radar - Daily Top Picks"
Get-ScheduledTaskInfo -TaskName "Krakow Property Radar - Daily Top Picks"
```

Remove only the daily task:

```powershell
.\scripts\uninstall_daily_top_picks_task.ps1
```

These scripts do not modify the existing `Krakow Property Radar` task.

The PowerShell launcher resolves the repository from its own location, uses `.venv\Scripts\python.exe` directly, appends output to `logs\property_radar.log`, and prevents overlap with an exclusively opened lock file. A leftover `property_radar.lock` file is harmless because only the live operating-system file handle represents an active run.

Test the launcher without SQLite writes or Telegram delivery:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\run_property_radar.ps1 -DryRun
```

### Preferred setup: ScheduledTasks commands

Run PowerShell as the Windows user that owns the project and Gmail OAuth token. These commands create a task that repeats every 10 minutes, starts after missed runs, ignores overlapping starts, has no execution time limit, and is not stopped because battery power is in use:

```powershell
$taskName = "Krakow Property Radar"
$scriptPath = (Resolve-Path ".\scripts\run_property_radar.ps1").Path
$action = New-ScheduledTaskAction `
    -Execute "powershell.exe" `
    -Argument "-NoProfile -NonInteractive -ExecutionPolicy Bypass -File `"$scriptPath`""
$trigger = New-ScheduledTaskTrigger `
    -Once `
    -At (Get-Date).AddMinutes(1) `
    -RepetitionInterval (New-TimeSpan -Minutes 10)
$settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries
$task = New-ScheduledTask -Action $action -Trigger $trigger -Settings $settings
$credential = Get-Credential `
    -UserName "$env:USERDOMAIN\$env:USERNAME" `
    -Message "Credentials used by the unattended property-radar task"
Register-ScheduledTask `
    -TaskName $taskName `
    -InputObject $task `
    -User $credential.UserName `
    -Password $credential.GetNetworkCredential().Password `
    -Force
Remove-Variable credential
```

The password is supplied directly to Windows Task Scheduler and is not stored by this project. Using password logon allows the task to run while the user is logged off. Organization policies may require a managed service account or the “Log on as a batch job” right instead.

Manage the task with:

```powershell
Get-ScheduledTask -TaskName "Krakow Property Radar"
Get-ScheduledTaskInfo -TaskName "Krakow Property Radar"
Start-ScheduledTask -TaskName "Krakow Property Radar"
Disable-ScheduledTask -TaskName "Krakow Property Radar"
Enable-ScheduledTask -TaskName "Krakow Property Radar"
Unregister-ScheduledTask -TaskName "Krakow Property Radar" -Confirm:$false
```

### Alternative setup: Task Scheduler GUI

1. Open Task Scheduler and choose **Create Task** (not Basic Task).
2. On **General**, select the same Windows account that owns the project and choose **Run whether user is logged on or not**.
3. On **Triggers**, create a daily trigger, repeat it every 10 minutes for **Indefinitely**, and enable it.
4. On **Actions**, set the program to `powershell.exe` and arguments to `-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "D:\Projects\krakow-property-radar\scripts\run_property_radar.ps1"`.
5. On **Settings**, enable **Run task as soon as possible after a scheduled start is missed**, select **Do not start a new instance** when already running, and disable any execution-time cutoff.
6. On **Conditions**, allow starting on battery and do not stop the task when switching to battery power if this machine can run unattended on battery.
7. Save the task, provide the account password when prompted, then use **Run** once and inspect `logs\property_radar.log`.

## Buyer-specific Top Picks

Top Picks answer a buyer-specific question: which currently known physical homes are the
strongest purchase candidates? Hard eligibility comes first. The ranking then combines
buyer-profile fit, explicit information confidence, and a deliberately small
known-inventory price-context adjustment. The price comparison is not
a valuation or a bargain claim: a lower supported known-inventory median can add at most
four ranking points and cannot make a poor-fit home outrank a strong fit.

Confidence is separate from factual inference. Unknown parking is `LOW` confidence and
reduces rank; missing year, condition, or outdoor-space details produces `MEDIUM`
confidence. Verified parking plus complete useful details can be `HIGH`. The
buyer-facing classes are `STRONG_CANDIDATE`, `WORTH_REVIEWING`, and `LOW_PRIORITY`.
Top Picks return only the first two, so they do not fill a quota with weak candidates.
Known major-renovation needs reduce personal fit; missing facts do not fabricate a
negative condition.

Confirmed cross-source clusters contribute one deterministic representative while source
records and price history remain independent. Very strong `POSSIBLE` duplicate overlap
may suppress one presentation candidate, but those records are not merged and the
cluster tables remain unchanged.

Inspect the current buyer ranking locally, without delivery, Gmail, translation, or
writes:

```powershell
.\.venv\Scripts\python.exe -m app.monitoring.buyer_ranking --limit 10
```

The report separates `STRONG_CANDIDATE`, `WORTH_REVIEWING`, and `LOW_PRIORITY` entries.
It includes database/source identity, cluster context, home type, location, price, area,
PLN/m², rooms, parking, year, detected condition, personal fit, confidence, neutral
market context, positives, and tradeoffs. It reports known inventory only; it does not
prove current availability.

## Local development setup

Python 3.14 or newer is required.

```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

Copy `.env.example` to `.env` only when local secrets are needed. Store all secrets in `.env` and never commit that file.

Run the checks with:

```powershell
.\.venv\Scripts\python.exe -m ruff check .
.\.venv\Scripts\python.exe -m pytest
```
