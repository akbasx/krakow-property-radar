# Targeted data capture for Buyer Criteria V2

Access/compliance: this phase uses already stored listing text and locally saved evidence only. No new source adapter, HTTP request, crawling, paid API, maps service, dependency, or runner. The six sources retain their existing access paths and share one normalizer.

## Extraction changes

- Administrative fee: decimal-point currency, Polish administrative-charge labels and the English monthly label. An explicit administrative charge remains usable when an advert also mentions investment rental potential. Bare rental payments, parking charges, annual/per-area charges, and combined utility estimates remain unknown.
- Elevator: explicit structured English booleans and residential plural wording. Future lifts, service/goods/car lifts and conflicting evidence cannot create a positive fact.
- Legal: hyphenated cooperative ownership, explicit separate ownership, structured ownership and inflected KW wording. KW retains the existing stated-register category; it never establishes clean title. Hypothetical/question wording stays unknown.
- Building: labelled building sections with metadata before an explicit good-condition statement; completed roof, common-area, building-installation and thermal work. Unit/kitchen/bath work, generic high standard and planned work are excluded.
- Transport: explicit English stop labels, PKP station access, walking/from/to wording and shared tram/bus stop distances. Decimal-safe clause boundaries preserve prices. A later reference to travel into the centre does not erase a separately stated stop distance.
- Existing local-file enrichment proposals now reuse these rules and their conflict guards; CLI field selection accepts the existing V2 fields.

Buyer Criteria V2 scoring is unchanged, including unknown neutrality. The `secondary_effect` function was compared structurally with revision 7f4abd8 and is identical. Floor/total-floor extraction and all eligibility/notification policy are unchanged.

## Evidence review and rehearsal

Disposable SQLite backup: 2026-10-18T21:46:19.731675+00:00. Inventory: 4512 saved source listings. Original text evidence was checked against current extraction before changes. 47 source evidence rows support 46 distinct canonical field additions on 33 canonical listings (34 source listing IDs provide the evidence). Repeated identical assertions were coalesced; known fields, member conflicts and manual overrides are guarded.

Every reviewed candidate records listing/source identity, URL, field, current/proposed values, exact evidence summary, HIGH confidence, evidence hash, canonical owner and manual/conflict status. The complete local review is `logs/targeted_capture/review.json`; operation evidence is intentionally not committed.

Applications use the existing proposal/apply implementation with explicit field selection and no overwrite. They add reviewed canonical manual enrichment facts, never edit source observations. The rehearsal preserves every non-manual table byte-for-byte logically, including all 73 legacy source enrichments, parser-parity source facts, identities, URLs, prices, price history, buyer decisions, Shared Buyer and outbox/history. Existing manual columns are unchanged except approved previously empty target fields and their update timestamp. Integrity: ok. FK violations: 0.

Unknown/ambiguous examples excluded from recovery include DB 2768 (rent plus combined administrative/utilities estimate), DB 2650 (KW can be established), planned elevators such as DB 2150, vague communication claims, and unit-only works. No conflicting candidate or manual override was applied. Pre-existing floor ambiguity is outside this phase.

## Facts added

| Existing field | Distinct canonical facts |
|---|---:|
| Monthly administrative fee | 15 |
| Elevator | 1 |
| Ownership | 5 |
| Building condition | 19 |
| Transport | 6 (4 rail times, 1 tram distance, 1 bus distance) |

Fees range from 650 to 1,028 PLN/month. The elevator fact is explicit seventh-floor residential elevator evidence. Ownership additions comprise 3 stated registers, 1 cooperative ownership and 1 explicit separate ownership. Building additions comprise 5 renovated and 14 good. Transportation values retain the stated units/times without inferring walking.

Canonical facts by source: Otodom 4, OLX 0, Morizon 11, Gratka 19, Nieruchomości Online 11, Domiporta 1. Canonical manual precedence can improve effective evidence on confirmed source siblings as well; effective coverage below therefore does not equal the count of newly written manual cells.

## Before/after effective evidence coverage

Counts cover all saved source rows; sources are not targeted toward equal coverage.

| Source | Rows | Fee | Elevator | Ownership | Building | Transport |
|---|---:|---:|---:|---:|---:|---:|
| Otodom | 1302 | 0 → 1 | 16 → 16 | 3 → 3 | 0 → 4 | 3 → 3 |
| OLX | 22 | 0 → 0 | 0 → 0 | 0 → 0 | 0 → 0 | 0 → 0 |
| Morizon | 727 | 0 → 7 | 28 → 29 | 16 → 16 | 1 → 6 | 3 → 4 |
| Gratka | 665 | 0 → 8 | 34 → 35 | 31 → 34 | 1 → 6 | 3 → 4 |
| Nieruchomości Online | 1279 | 1 → 4 | 12 → 12 | 6 → 8 | 0 → 5 | 0 → 1 |
| Domiporta | 517 | 0 → 0 | 8 → 8 | 1 → 1 | 0 → 1 | 0 → 1 |

## Top20 before/after

Top20 order and scores are identical. O = Otodom; N = Nieruchomości Online.

| Rank | DB ID | Source | Before | After |
|---:|---:|---|---:|---:|
| 1 | 4442 | O | 75 | 75 |
| 2 | 602 | O | 70 | 70 |
| 3 | 657 | O | 70 | 70 |
| 4 | 2876 | N | 69 | 69 |
| 5 | 2817 | N | 68 | 68 |
| 6 | 2795 | N | 67 | 67 |
| 7 | 3629 | N | 67 | 67 |
| 8 | 4483 | N | 66 | 66 |
| 9 | 4475 | N | 66 | 66 |
| 10 | 3089 | N | 66 | 66 |
| 11 | 3419 | N | 66 | 66 |
| 12 | 3050 | N | 65 | 65 |
| 13 | 3150 | N | 64 | 64 |
| 14 | 3041 | N | 63 | 63 |
| 15 | 1219 | N | 63 | 63 |
| 16 | 3071 | N | 62 | 62 |
| 17 | 2951 | N | 62 | 62 |
| 18 | 2995 | N | 62 | 62 |
| 19 | 3107 | N | 62 | 62 |
| 20 | 3363 | N | 62 | 62 |

## Source distributions before/after

| Source | Top20 | Top50 | Top100 |
|---|---:|---:|---:|
| Otodom | 3 → 3 | 10 → 10 | 23 → 23 |
| OLX | 0 → 0 | 0 → 0 | 0 → 0 |
| Morizon | 0 → 0 | 1 → 1 | 1 → 1 |
| Gratka | 0 → 0 | 0 → 0 | 0 → 0 |
| Nieruchomości Online | 17 → 17 | 38 → 38 | 73 → 73 |
| Domiporta | 0 → 0 | 1 → 1 | 3 → 3 |

## Meaningful rank changes

No Top20 entry or exit. Examples from explicit new evidence: DB 2214 #257 → #182 (46 → 48), DB 2213 #404 → #333 (42 → 44), DB 2503 #1053 → #848 (14 → 18). No weights were adjusted to cause movement. Full impact: `logs/targeted_capture/impact.json`.

## Validation and operation

Focused extraction/enrichment checks: 158 passed. Snapshot rehearsal used the existing apply function and passed exhaustive preservation/integrity checks. Full-suite and final production receipts are recorded with the completion report. Deployment uses the existing maintenance barrier, SQLite-aware backup and field-specific existing enrichment apply path. Buyer assessments refresh on read; no opportunity-score, identity, price, event, outbox or buyer-state rewrite is needed.
