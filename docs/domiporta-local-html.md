# Domiporta local HTML inventory

## Access and compliance (recorded before implementation)

This adapter processes only HTML manually saved and supplied by the user. The
user authorized copying only these snapshots into the isolated development
worktree. It performs no Domiporta requests, browsing, redirects, remote image
loads, tracking-link requests, CAPTCHA/WAF interaction, or automated extraction
from the website. This authorization covers local processing only; it does not
establish permission for a future network adapter. No network adapter is added.

## Snapshot evidence and existing support

The available set is `apartments_p1.html` through `apartments_p11.html`, and
`houses_p1.html` through `houses_p6.html`: exactly 17 readable HTML files,
covering all 11 apartment and 6 house pages. There are no read failures,
duplicate filenames, extra HTML files or missing sequence numbers. The newly
supplied `houses_p1.html` was copied locally and its SHA-256 matches the original.

Before the initial HTML implementation, support consisted only of the canonical
`domiporta` source in backfill's known sources and the `Domiporta` presentation
label. The local HTML adapter now supplies URL/identity helpers for ordinary
numeric offers and namespaced DPRP units. There is still no Domiporta Gmail
parser or monitoring adapter. Email/monitoring identity compatibility therefore
remains unverified; future adapters should reuse these helpers and must review
compatibility before production use.

Each saved page has one `h1.summary__title` and one
`.listing__container > .js-listing.ext-list` results wrapper. Exactly one
`article.sneakpeak` under `ul.grid > li.grid-item` represents a card, with
`data-detail-id`, offer links, title, visible location, description, and repeated
desktop/mobile price/area/room fields. Houses additionally have a separate plot
area (`--area-h`), which must never become usable floor area. Pagination lives
outside the grid. Editorial/statistics sections, navigation, contact UI, banners
and footer are not card evidence. Promotion changes a badge, not offer identity.

Ordinary offers use `/nieruchomosci/sprzedam-mieszkanie-.../<numeric-id>`,
`sprzedam-kawalerke-.../<numeric-id>` or `sprzedam-dom-.../<numeric-id>`.
New-development unit cards also use `/nowe/ogloszenie/<slug>_<unit-id>` with
matching `/DPRP/<unit-id>` markers. The observed units have distinct IDs even
when titles, location and descriptions match. Repeated URL references inside
each card agree with the card marker. These explicit IDs are namespaced as
`dprp-<unit-id>` to avoid collision with ordinary numeric offer IDs. They are not
URL-hash fallbacks.

## Design

The adapter reuses shared saved-card normalization, condition semantics, parking
normalization, `PropertyListing`, and `InventorySeed(preserve_existing=True)`.
Only matching explicit URL/card IDs are accepted; there is no hash fallback.
Page context, URL type (when present) and visible type must agree. Duplicate copies
are validated before deduplication. Material price, rooms, usable-area, identity
or type contradictions are skipped with explicit reasons. Rounded whole-metre
title areas are allowed; exact card fields must agree. Plot/garden areas are
never compared as usable area. Truncated street names and snippets that consume
the following sentence remain unknown; explicit street evidence before a clear
narrative separator can be retained.

If an identity is valid under different property types across saved files, the
import command stops before opening a database. Its dry-run also returns a
nonzero conflict result; the first encountered candidate is retained only for
diagnostic comparison, never imported while the conflict exists.

URL validation allows HTTPS on exactly `domiporta.pl` or `www.domiporta.pl`, and
observed root-relative offer paths. Credentials, unsafe ports, controls,
backslashes, malformed paths, unrelated routes, external hosts and unsafe
schemes are rejected. Queries/fragments are stripped only after offer-path
validation. No wrapped links were needed and none are decoded.

`--dry-run --skip-db-comparison` parses without opening any DB. Actual imports
use the existing SEEDED path with preservation of existing facts. This creates
no monitoring events, price history, notification outbox, persisted
recommendations, Daily Top Picks runs, or Telegram sends. Local buyer ranking
is calculated by the existing inventory service without executing delivery.


## Real snapshot audit (2026-10-04)

The original 16 files were inspected before selectors were implemented. The
newly supplied `houses_p1.html` was inspected independently before the complete
17-file audit. Apartments and houses use the same card layout, with optional
promotion and house plot-area elements. All required facts survived saving
except the room field on ten cards. No wrapped URLs were observed. Navigation,
pagination, sidebar, recommendations and editorial/statistics content are
outside the result-card boundary; existing regression tests confirm that extra
property-like content there cannot affect the parsed offers.

| Exact snapshot | Raw | Valid / unique | Invalid | Promoted |
|---|---:|---:|---:|---:|
| `apartments_p1.html` | 36 | 34 | 2 | 0 |
| `apartments_p2.html` | 36 | 33 | 3 | 4 |
| `apartments_p3.html` | 36 | 33 | 3 | 4 |
| `apartments_p4.html` | 36 | 32 | 4 | 4 |
| `apartments_p5.html` | 36 | 34 | 2 | 2 |
| `apartments_p6.html` | 36 | 34 | 2 | 0 |
| `apartments_p7.html` | 36 | 30 | 6 | 5 |
| `apartments_p8.html` | 36 | 35 | 1 | 3 |
| `apartments_p9.html` | 36 | 36 | 0 | 4 |
| `apartments_p10.html` | 36 | 36 | 0 | 4 |
| `apartments_p11.html` | 8 | 7 | 1 | 1 |
| `houses_p1.html` | 36 | 30 | 6 | 2 |
| `houses_p2.html` | 36 | 27 | 9 | 1 |
| `houses_p3.html` | 36 | 29 | 7 | 2 |
| `houses_p4.html` | 36 | 31 | 5 | 1 |
| `houses_p5.html` | 36 | 32 | 4 | 1 |
| `houses_p6.html` | 27 | 25 | 2 | 0 |

The table covers the full supplied 17-file sequence. This validates saved-file
coverage, not current website availability or production inventory coverage.

| Metric | Apartments | Houses |
|---|---:|---:|
| Files | 11 | 6 |
| Raw cards | 368 | 207 |
| Valid cards before deduplication | 344 | 174 |
| Retained unique identities | 344 | 173 |
| Invalid/skipped | 24 | 33 |
| Promoted cards | 31 | 7 |
| Within-file duplicates | 0 | 0 |
| Across-file duplicates | 0 | 1 |
| Explicit IDs in raw cards (all conventions) | 368 | 207 |
| Explicit IDs retained (all conventions) | 344 | 173 |
| Ordinary numeric IDs in raw cards | 305 | 207 |
| Ordinary numeric IDs retained (unique) | 281 | 173 |
| DPRP unit IDs in raw cards | 63 | 0 |
| DPRP unit IDs retained | 63 | 0 |
| Fallback identities | 0 | 0 |
| Missing price | 0 | 0 |
| Missing area | 0 | 0 |
| Missing rooms | 2 | 8 |
| Missing location | 0 | 0 |
| Missing usable url | 0 | 0 |
| Retained min/max price (PLN) | 360000 / 900000 | 195000 / 900000 |
| Retained min/max area (m2) | 60.0 / 121.0 | 60.0 / 750.0 |

Combined: **17 files, 575 raw cards, 518 valid cards before deduplication,
517 retained unique offers, 344 apartments, 173 houses, 57 invalid, 1 across-file
duplicate, 0 within-file duplicates, 517 retained explicit IDs (454 ordinary
numeric + 63 DPRP), 0 fallback IDs, 0 identity/type conflicts, 38 promoted cards**.
All 575 raw cards have usable explicit URL identities: 512 ordinary numeric
references and 63 DPRP references, representing 574 distinct identities
(511 ordinary numeric + 63 DPRP). There are no apartment/house identity collisions.
Existing deterministic regressions also verify promoted repeats and identity
stability after price, query and fragment changes.

## Findings from houses_p1 and comparison with the incomplete audit

`houses_p1.html` has 36 cards, 30 valid cards, 6 skips and 2 promoted cards.
Its heading, results wrapper, direct `li.grid-item > article.sneakpeak` boundary,
desktop/mobile fields, house plot-area field and promotion badge match pages
2–6. All 36 URLs use the existing `/nieruchomosci/sprzedam-dom-.../<numeric-id>`
convention and agree with numeric card markers. No new layout, URL convention,
wrapped links, fallback identity or unsupported card behavior was found.
Editorial/statistics headings remain below the grid and outside parsing.
The page title says approximately 206 offers, while earlier house snapshots
say approximately 207. These separately saved pages are not asserted to be one
simultaneous live search capture; stable-ID deduplication handles their overlap.

The six skips are three missing room fields and three area contradictions;
these are already covered by existing validation. The complete-set follow-up
therefore makes no parser, fixture or test changes and does not weaken validation.

Offer `156819059` appears on both `houses_p1.html` (card 36) and `houses_p2.html`
(card 1). Both copies have matching normalized facts, including price, area,
rooms, type and canonical URL. They retain one identity. The 30 valid cards in
page 1 therefore add **29** unique houses.

| Metric | Previous incomplete set | Complete set | Difference |
|---|---:|---:|---:|
| Apartment pages | 11 | 11 | 0 |
| House pages | 5 | 6 | +1 |
| Total files | 16 | 17 | +1 |
| Raw cards | 539 | 575 | +36 |
| Valid cards before deduplication | 488 | 518 | +30 |
| Retained unique offers | 488 | 517 | +29 |
| Retained apartments | 344 | 344 | 0 |
| Retained houses | 144 | 173 | +29 |
| Skipped cards | 51 | 57 | +6 |
| Promoted cards | 36 | 38 | +2 |
| Within-file duplicates | 0 | 0 | 0 |
| Across-file duplicates | 0 | 1 | +1 |
| Ordinary numeric retained identities | 425 | 454 | +29 |
| DPRP retained identities | 63 | 63 | 0 |
| Identity/type conflicts | 0 | 0 | 0 |

All apartment metrics and both price ranges are unchanged. The house area range
expands from 61–316 m2 to 60–750 m2 because page 1 contains valid offers at both
new extremes: `156823894` (Regulice, 60 m2, 315000 PLN, 2 rooms) and `156929109`
(a former dairy listed as a house in Sławice Szlacheckie, 750 m2, 830000 PLN,
10 rooms). URL, page and visible type evidence agree; the parser does not
infer the property type from either title. Missing rooms increase from 7 to 10
combined, usable-area contradictions from 35 to 38, and room contradictions
remain 9. Other missing
core fields remain zero. These changes fully account for the six extra skips.

Skip reasons:

| Reason | Apartments | Houses |
|---|---:|---:|---:|
| `conflicting_rooms` | 8 | 1 |
| `conflicting_usable_area` | 14 | 24 |
| `missing_rooms` | 2 | 8 |

Representative retained offers:

| Type / ID | Location | PLN | Area m2 | Rooms |
|---|---|---:|---:|---:|
| apartments / `156943285` | Kraków, Dębniki, Sidzina, Leona Petrażyckiego | 849000 | 70.83 | 4 |
| apartments / `156942096` | Skawina | 650000 | 68.23 | 3 |
| houses / `156937164` | Targowisko | 839000 | 113.95 | 5 |
| houses / `156936946` | Krzyszkowice | 750000 | 173.29 | 5 |
| houses / `156819059` (cross-page repeat) | Kłaj | 829000 | 94.14 | 4 |

Representative skipped cards with exact reasons:

- `apartments_p1.html`, card 27, `156929040`: `conflicting_rooms`; structured fields say 4, title and snippet say 2.
- `apartments_p1.html`, card 36, `156923090`: `conflicting_usable_area`; card says 135 m2, title says 90 m2.
- `houses_p1.html`, card 1, `156944528`: `missing_rooms`; both mobile and desktop room fields are absent.
- `houses_p1.html`, card 6, `156936302`: `missing_rooms`; no structured room field survives.
- `houses_p1.html`, card 13, `156924479`: `conflicting_usable_area`; card says 244.80 m2, title says 244 m2, exceeding the existing 0.5 m2 whole-metre title tolerance.
- `houses_p1.html`, card 24, `156875352`: `conflicting_usable_area`; card says 60.30 m2, title says 90 m2.
- `houses_p1.html`, card 26, `156834356`: `missing_rooms`; no structured room field survives.
- `houses_p1.html`, card 29, `156824372`: `conflicting_usable_area`; card/title say 145.70 m2, snippet explicitly says usable area 132.32 m2.
- `houses_p2.html`, card 3, `156816347`: `conflicting_usable_area`; card says 155 m2, snippet explicitly says usable area 119 m2.
- `houses_p2.html`, card 26, `156759837`: `missing_rooms`; no structured room field survives, despite a 5-room headline. The parser does not substitute a headline guess.

All missing price, area, location and usable-URL counts are zero. No malformed URL, identity ambiguity, price contradiction or type conflict was observed in this real set.

## Isolated dry-run and safety

Run with this worktree Python and `PYTHON_DOTENV_DISABLED=1`:

```powershell
.\.venv\Scripts\python.exe -m app.inventory.backfill --source domiporta --path .\data\manual_inventory\domiporta --dry-run --skip-db-comparison
```

Exit 0; all 17 files readable; 575 raw cards, 518 valid cards before
deduplication, 517 retained unique offers and 57 skips. Totals match the tables
above. The parser-only option opened no database. The ordinary `--dry-run` path
is separately regression-tested against an explicit temporary test DB with
unchanged file hash. This worktree has no `data/property_radar.db`. Existing
production identities and production-new counts were not checked. The real
snapshot audit reports zero URL/card identity mismatches and zero type conflicts;
production DB identity compatibility remains unverified.

The exact requested command without `--skip-db-comparison` was also run after
verifying that the development worktree's default DB file did not exist. It
returned exit 0 and the same counts, with existing DB identities unavailable.
It neither opened nor created an inventory database.

The seed preservation test retains richer title, location, URL, street, parking and evidence, condition, construction year, floor/total floors, balcony, terrace and garden. The current preservation architecture retains all existing listing facts and prices; only observation timestamps may advance.

Tests use temporary databases and block socket connections and Telegram sends. They verify SEEDED origins and zero price-history, outbox and persisted recommendation rows. Actual snapshot imports, monitoring delivery and Daily Top Picks were not executed.

Only authorized HTML snapshots were copied from the primary worktree. No production DB was accessed or mutated; no production process or Scheduled Task was touched; no Telegram message was sent; no Domiporta request or crawl occurred. Real snapshots and the local audit JSON remain gitignored. Only small sanitized deterministic card fixtures are tracked. No dependencies or schema changes were added.

## Validation

- Targeted Domiporta, manual backfill, Otodom, OLX, Morizon apartment/house,
  Gratka and Nieruchomosci Online HTML tests: **310 passed**.
- Full `python -m pytest -q`: **971 passed**.
- `python -m ruff check .`: **all checks passed**.
- `git diff --check`: passed.
- Exact requested and parser-only full-set dry-runs: exit 0, 517 unique offers.

## Initial implementation files

- `app/inventory/domiporta_html.py`: independent local adapter and URL/identity helpers.
- `app/inventory/backfill.py`: source registration.
- `app/inventory/backfill_audit.py`: Domiporta audit/identity comparison and optional DB exclusion.
- `app/inventory/backfill_cli.py`: parser-only audit option and pre-import identity/type guard.
- `tests/test_domiporta_html_import.py`: deterministic regression and isolated DB checks.
- `tests/test_manual_inventory_backfill.py`: supported-source expectations.
- `tests/fixtures/domiporta_apartments_results.html`: sanitized normal, promoted and DPRP cards.
- `tests/fixtures/domiporta_houses_results.html`: sanitized normal and promoted house cards.
- `README.md`: usage and audit link.
- `docs/domiporta-local-html.md`: access note, architecture and exact real-snapshot audit.

The complete-set follow-up changes only this audit document and the README's
outdated missing-page reference. Parser code, tests and sanitized fixtures remain
unchanged. The copied real page and regenerated local audit JSON remain gitignored.

Implementation is ready for merge review and a separately authorized future
production backfill. All 17 supplied snapshots are now covered. Production
identity comparison and email/monitoring integration remain outside this
isolated validation; the monitoring/email parser gap is unchanged. No production
import was performed.
