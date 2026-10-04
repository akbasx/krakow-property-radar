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
`houses_p2.html` through `houses_p6.html`: 16 files. `houses_p1.html` is absent
from the user-supplied source directory. The expected 17-page set is incomplete.

Existing support consists of the canonical `domiporta` source in backfill's known
sources and the `Domiporta` presentation label. There is no Domiporta Gmail
parser, URL identity helper, or monitoring adapter. Email/monitoring identity
compatibility therefore remains unverified; any future adapter should reuse the
validated numeric offer ID and must review compatibility before production use.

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

All 16 readable files were inspected before selectors were implemented. Apartments and houses use the same card layout, with optional promotion and house plot-area elements. All required facts survived saving except the room field on seven cards. No wrapped URLs were observed. Navigation, pagination, sidebar, recommendations and editorial/statistics content are outside the result-card boundary; regression tests inject extra property-like content there and confirm it cannot affect the parsed offers.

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
| `houses_p2.html` | 36 | 27 | 9 | 1 |
| `houses_p3.html` | 36 | 29 | 7 | 2 |
| `houses_p4.html` | 36 | 31 | 5 | 1 |
| `houses_p5.html` | 36 | 32 | 4 | 1 |
| `houses_p6.html` | 27 | 25 | 2 | 0 |

`houses_p1.html` was not supplied; it was neither inspected nor imported. No complete-house-search coverage claim is made.

| Metric | Apartments | Houses |
|---|---:|---:|
| Files | 11 | 5 |
| Raw cards | 368 | 171 |
| Valid cards | 344 | 144 |
| Unique identities | 344 | 144 |
| Invalid/skipped | 24 | 27 |
| Promoted cards | 31 | 5 |
| Within-file duplicates | 0 | 0 |
| Across-file duplicates | 0 | 0 |
| Explicit IDs in raw cards | 368 | 171 |
| Explicit IDs retained | 344 | 144 |
| DPRP unit IDs retained | 63 | 0 |
| Fallback identities | 0 | 0 |
| Missing price | 0 | 0 |
| Missing area | 0 | 0 |
| Missing rooms | 2 | 5 |
| Missing location | 0 | 0 |
| Missing usable url | 0 | 0 |
| Retained min/max price (PLN) | 360000 / 900000 | 195000 / 900000 |
| Retained min/max area (m2) | 60.0 / 121.0 | 61.0 / 316.0 |

Combined: **16 files, 539 raw cards, 488 valid unique offers, 344 apartments, 144 houses, 51 invalid, 0 duplicates, 488 retained explicit IDs (425 ordinary + 63 DPRP), 0 fallback IDs, 0 identity/type conflicts, 36 promoted cards**. The 539 raw URL identities are also distinct. Real-data duplication was not observed; deterministic regression cases verify promoted, within-file and cross-file repeats and changed prices.

Skip reasons:

| Reason | Apartments | Houses |
|---|---:|---:|---:|
| `conflicting_rooms` | 8 | 1 |
| `conflicting_usable_area` | 14 | 21 |
| `missing_rooms` | 2 | 5 |

Representative retained offers:

| Type / ID | Location | PLN | Area m2 | Rooms |
|---|---|---:|---:|---:|
| apartments / `156943285` | Kraków, Dębniki, Sidzina, Leona Petrażyckiego | 849000 | 70.83 | 4 |
| apartments / `156942096` | Skawina | 650000 | 68.23 | 3 |
| houses / `156819059` | Kłaj | 829000 | 94.14 | 4 |
| houses / `156819056` | Targowisko | 839000 | 102.33 | 5 |

Representative skipped cards with exact reasons:

- `apartments_p1.html`, card 27, `156929040`: `conflicting_rooms`; structured fields say 4, title and snippet say 2.
- `apartments_p1.html`, card 36, `156923090`: `conflicting_usable_area`; card says 135 m2, title says 90 m2.
- `houses_p2.html`, card 3, `156816347`: `conflicting_usable_area`; card says 155 m2, snippet explicitly says usable area 119 m2.
- `houses_p2.html`, card 26, `156759837`: `missing_rooms`; no structured room field survives, despite a 5-room headline. The parser does not substitute a headline guess.

All missing price, area, location and usable-URL counts are zero. No malformed URL, identity ambiguity, price contradiction or type conflict was observed in this real set.

## Isolated dry-run and safety

Run with this worktree Python and `PYTHON_DOTENV_DISABLED=1`:

```powershell
.\.venv\Scripts\python.exe -m app.inventory.backfill --source domiporta --path .\data\manual_inventory\domiporta --dry-run --skip-db-comparison
```

Exit 0; all 16 files readable; totals match the table above. The parser-only option opened no database. The ordinary `--dry-run` path is separately regression-tested against an explicit temporary test DB with unchanged file hash. This worktree has no `data/property_radar.db`. Existing production identities and production-new counts were not checked.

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
- Isolated parser-only real-snapshot dry-run: exit 0, 488 unique offers.

## Changed files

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

Implementation is ready for merge review and a separately authorized future
production backfill. Production identity comparison and the missing house page
remain outside this isolated validation. No production import was performed.
