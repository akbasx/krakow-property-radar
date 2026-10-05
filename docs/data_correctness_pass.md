# First inventory data-correctness pass

This branch inherits audit tooling and synthetic tests from audit commit
`60653f63376a5c1059608ccfe1eb537c759086b8`, based on production code commit
`2a85b9b63232f6875dc541686cc095e5ee045404`. It changes parsing and legacy condition
interpretation. It does not correct persisted production facts or deploy anything.

Access/compliance: existing authorized-email and user-saved local-file adapters
only. Root causes were checked against the local audit dated 2026-10-05 and selected
existing saved cards. No website, redirect, Gmail API, backfill command, production
write, worker/task control, or Telegram delivery was invoked. Production-derived
evidence stays outside Git; the new fixtures are synthetic reconstructions.

## Price

OLX row 1122's whole-card text starts with a title mentioning 7,150 PLN monthly
income. `_parse_price(card_text)` selected that first amount before the sale price.
The existing local card's `data-testid="ad-price"` field displays 884,000 PLN.
The inherited function reproduces 7,150; the corrected local-file parser returns
884,000 for the same card identity.

The adapter now prefers the explicit price field. Older unmarked cards remain
supported through isolated paragraph/span fields containing only a positive price
and optional negotiation suffix. Title descendants, monthly-income/payment wording
and price-per-area fields cannot supply a sale price. Multiple distinct unmarked
amounts or an invalid explicit field cause a missing-price failure, rather than a
guess. Tests cover both marked/unmarked income titles, nested negotiation,
Unicode thousands separators, decimal formats, missing/ambiguous prices, monthly
payments and unit prices. Source identity and URL generation are unchanged.

## Condition

The historical classifier introduced in `c175d27` assigned `new` to explicit
`stan deweloperski` and generic `nowe` wording; `ffdef06` extended that behavior.
Otodom's authorized-email `_parse_card` passes title/card text to that shared
classifier and persists its result. Commit `59a4f8c` fixed classification to use
`developer_standard`, but `effective_property_condition` continued preferring the
old explicit `new`. Its old behavior is also reproduced deterministically.

Only the legacy NEW/developer-standard conflict now overrides an explicit value.
Developer-standard evidence wins over NEW, missing and unknown conditions. Other
explicit modern/renovated/needs-renovation facts retain their precedence, including
verified overlays. New-build/primary-market wording alone remains unknown; no
NEW inference or broad condition enrichment is added. In the local audit snapshot,
exactly rows 1205 and 1294 have this NEW/developer-standard conflict. The other
legacy NEW interiors still require review.

Tests cover the two title patterns using synthetic offers, unfinished new units,
new-build-only and ambiguous wording, all existing condition classes, legacy
precedence and both scoring services. Existing opportunity scoring loses exactly
the inappropriate +5 NEW reward; buyer assessment detects developer standard,
omits its +8 ready-condition reward and shows the finishing caution. Weights and
thresholds are unchanged.

Persisted opportunity score/tier/reasons/cautions are stored on listings and can
remain stale until controlled rescoring. RecommendationService recomputes
opportunity and buyer assessment at report time using effective facts. Buyer
assessment produces personal-fit and ranking scores, with market and confidence
adjustments. Telegram's main 0–100 headline uses buyer `ranking_score`; explicitly
labeled opportunity sections use opportunity score. Recommendation history also
stores the delivered opportunity score. These are different existing metrics;
this branch does not redesign or calibrate them.

## Streets and locality

Five reproduced contamination patterns are bounded using existing source fields:

1. Nieruchomości Online alert title repeated/concatenated into whole-card text,
   followed by locality/price/parameters. Shared alerts now take street evidence
   from isolated location/title/link fields, never the flattened card.
2. Morizon/Gratka saved `.description__content` concatenating a separate
   advertisement/title span, prose and date footer. Street fallbacks read the
   individual child fields; condition/parking/year parsing is unchanged.
3. Prose after a street's sentence-ending period, corroborated by the location
   field (for example Półłanki or Domiporta Zbrojarzy).
4. Marketing text after the name without punctuation, or after an unspaced hyphen
   (for example Domiporta Bojki or Morizon/Gratka Wrobela).
5. Descriptive/title fragments after a short surname while the location supplies
   the full patron name (for example Szafrana/Tadeusza Szafrana).

The shared corroboration helper requires an explicit `ul.`/`ulica` and an exact
location component or whole-word suffix. It preserves the name spelling from the
snippet and uses the longest match. Multiple distinct street matches do not pick
a winner. It does not assume that every first/last location component is a street,
invent streets from estates, or use a marketing-word blacklist. Uncorroborated
cases retain source fallbacks and remain reviewable. The shared field regex cannot
cross newline boundaries. Alert adapters pass individual card-link fields for
street extraction, including locality-first cards, without changing their
existing title/location selection rules. Conflicting explicit street fields
remain unknown.

The existing Nieruchomości Online saved-HTML adapter already confined street
evidence to its dedicated title; it now uses the same bounded field helper.
Domiporta corroborates using its **full** structured location, before the
city/district projection removes street/estate components. Existing truncated
snippet safeguards remain in force.

Read-only application of these rules to stored local audit text removes the
HIGH_CONFIDENCE flag on **142 of 178** affected rows:

| Source | Flagged before | Corroborated/bounded corrections | Remaining |
| --- | ---: | ---: | ---: |
| Nieruchomości Online | 54 | 54 | 0 |
| Morizon | 58 | 42 | 16 |
| Gratka | 64 | 44 | 20 |
| Domiporta | 2 | 2 | 0 |

This is a conservative text projection, not a complete HTML re-import, production
change or claim that every parser defect is fixed. Child-field boundaries may
support further cases after card-specific review. All 54 affected MONITORED rows
are Nieruchomości Online in this snapshot. The remaining 36 high-confidence and
36 possible-only cases must not be bulk-truncated.

Representative corrections: 94 → `ul. Krakowska`; 1207 → `ul. Polna`;
2690 → `ul. Szafrana`; 3899 → `ul. Zbrojarzy`; 3941 → `ul. Bojki`.
Synthetic regressions preserve ordinary Testowa, full Jana Pawła II and hyphenated
Skłodowskiej-Curie names, and verify corroborated numeric 29 Listopada names.
Estate-only text remains unknown. No general numeric street or abbreviation
enrichment is attempted.

Shared `canonical_city` normalizes exact case-insensitive Krakow/Kraków aliases
to Kraków. The normalized listing model uses it for all adapters/imports;
the existing shared city/district parser and Domiporta component projection also
use it before choosing locality/district. The eight audited aliases are safe
future data-correction candidates. Other localities and estate-city anomaly 3844
are not guessed. Raw location strings used in Otodom identity hashes are unchanged.

## Identity decision

Defer all 16 locally resolvable Otodom tokens to a controlled alias migration.
The audit's collision checks show zero competing rows/alias targets, but that
snapshot alone does not install continuity mappings. Email observations always
use the price/URL-independent fallback hash. Saved Otodom seeds can carry an
alternate fallback identity; `upsert_seeded_inventory` can find the existing row,
add aliases and preserve its primary ID. Ordinary `upsert_observation` resolves
only already-persisted direct IDs/aliases. Switching email identity generation
before installing all applicable aliases could create another row, especially
after a title/location edit changes the fallback hash.

No identity-generation/repository/migration behavior changes in this branch.
Sixteen synthetic canonical-token/opaque-link observation pairs demonstrate
unchanged fallback continuity, distinct hashes, price-independent identity and
no new malformed identity/URL or duplicate same-source identities. This test does
not claim to migrate or validate unseen production mappings. A later operation
must recheck current collisions, install aliases transactionally, preserve primary
row IDs/history/FKs, and test both canonical and fallback lookup/replay. The 155
fallback identities and 150 unproven URL targets remain tracked gaps.

## Validation and controlled integration

The new suite audits temporary synthetic SQLite databases before/after corrected
parser outputs, proving price, condition and street flags disappear. It does not
use the production database or audit snapshot as a test fixture. Source/identity,
seed/monitoring, history and delivery regressions remain covered by the inherited
suites. Environment: isolated Python 3.14.7 venv with documented `.[dev]`
dependencies, pip 26.2.1, pytest 9.1.1, Ruff 0.16.10.

Final validation: **536 targeted tests passed** (43.00s); **1,100 full-suite tests
passed** (154.63s); Ruff passed; working/staged `git diff --check` passed;
`pip check` reported no broken requirements. The new suite contains 64 synthetic
cases. The local audit snapshot SHA-256 still matches its recorded checksum.
Production main and the inherited audit worktree remain clean at their preflight
commits. No production/task/worker/performance/Telegram action was taken.

Recommended next sequence, each production step separately authorized:

1. Review this branch and integrate it into an isolated integration branch,
   retaining its inherited audit tooling. Integrate the independently validated
   performance branch there; resolve conflicts without changing clustering
   semantics or scoring weights. Run full lint/tests on that combined revision.
2. Create a fresh consistent read-only inventory snapshot. Prepare a reviewed,
   identity-keyed correction manifest with expected old values and evidence:
   price 1122; conditions 1205/1294; eight city aliases; only individually verified
   street cases. Recheck current observations/manual overlays and exclude stale
   or ambiguous candidates. Test the transaction and current-weight rescoring on
   a disposable copy, with no notifications/backfills or fabricated price history.
3. In a separately approved maintenance operation, back up production and record
   code/DB versions, quiesce writers as required, deploy the validated combined
   code and apply the guarded fact-correction transaction. Preserve primary IDs,
   history, follow-ups, recommendations and verified manual facts. Record factual
   corrections separately from real observed market-price movements.
4. Rescore affected persisted listings with existing weights, audit integrity/FKs,
   identity continuity and targeted defects, review score/reason changes, then
   resume normal workers. Do not generate correction-triggered Telegram events.
   Keep Shared Buyer activation and Daily Top Picks disabled pending their own
   rollout review. Follow the recorded rollback procedure if validation fails.
5. Plan the 16-token alias migration separately, followed by targeted enrichment
   and later scoring calibration.

Explicitly deferred: 3,813 unknown parking values, 3,655 missing years, 3,874
missing conditions; 289 parking, 68 condition and four year reparse candidates;
ownership/TBS, unusual dimensions, floor contradiction, planned delivery,
estate-city verification, remaining street cases, geography and scoring
calibration. No automatic deployment or data repair is part of this branch.
