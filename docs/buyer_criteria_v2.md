# Buyer Criteria V2 — purchase policy and snapshot validation

Access/compliance: local normalization of already authorized saved listing/alert text only. No new source adapter, portal request, scraping, maps service, or access method. All six sources share the same normalized model and extraction rules.

## Fields and precedence

New normalized facts: `admin_fee_pln_month` (plus derived `admin_fee_pln_m2`), `tram_meters`, `tram_minutes`, `rail_meters`, `rail_minutes`, `bus_meters`, `bus_minutes`, `ownership_type`, and `building_condition`. Existing `floor`, `total_floors`, and `elevator` are reused; source elevator evidence is now persisted. Optional caution strings explain conflicts.

Canonical manual facts outrank structured source facts, which outrank text extraction. Contradictory text stays unknown, except conflicting building work becomes mixed. Structured/manual disagreements retain the stronger fact and a review caution. All new manual fields use the existing explicit CLI and canonical owner; overwrite protection is retained.

## Exact scoring

Adjustments apply only to sale buyer personal fit before the existing bounds and parking cap. Hard eligibility, opportunity scoring, confidence, value context, and location penalties retain their policies.

| Signal | Adjustment |
|---|---|
| Administrative fee ≤1,000 PLN/month **and** ≤15 PLN/m² | +3 |
| Administrative fee >1,500 PLN/month **or** >25 PLN/m² | −5 |
| Other stated fee | 0 |
| Apartment floor ≥2, explicit elevator | +3 |
| Apartment floor 3–4, explicitly no elevator | −5 |
| Apartment floor ≥5, explicitly no elevator | −7 |
| Ground floor | 0; privacy/security caution, omitted with garden |
| Explicit tram/rail ≤800 m or ≤10 min | +4 |
| Explicit bus ≤800 m or ≤10 min | +2 |
| Multiple transport modes | One bonus only; tram/rail preferred |
| Full/separate ownership or stated KW | +2; wording is evidence, not legal verification |
| Cooperative/other ownership | 0 |
| Restrictive/unclear legal evidence | 0; review caution |
| Building renovated / good | +4 / +2 |
| Building needs major work | −8 |
| Building mixed | 0; review caution |
| Every unknown optional fact | **0**, no confidence deduction |
| Combined secondary adjustment | **Capped at −12 … +8** |

Parking remains +24, budget headroom up to +18, Kraków/preferred location up to +22. Tests compare otherwise identical known/unknown optional fields across every source, and confirm parking, material affordability, and location advantages dominate the aggregate bonus. Unit renovation and building renovation are separate; a tenement building repair alone does not imply unit repair.

## Disposable current snapshot

Snapshot evaluated at 2026-10-18T20:46:01.918017+00:00; 4,511 observed source listings. An SQLite online backup was opened as a disposable copy; only that copy was migrated. Baseline disables secondary extraction and adjustment against the 63194d0 backbone at the same time/settings. The unit/building scope correction changes no existing snapshot unit classifications.

Coverage below is explicit effective evidence over **all saved rows**, including canonical manual overlays. Counts are not completeness rewards; floor alone and elevator alone do not imply an elevator convenience bonus.

| Source | Rows | Fee | Floor | Elevator | Both | Transport | Ownership | Building |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Otodom | 1302 | 0 | 35 | 16 | 1 | 3 | 3 | 0 |
| OLX | 22 | 0 | 1 | 0 | 0 | 0 | 0 | 0 |
| Morizon | 727 | 0 | 686 | 28 | 28 | 3 | 16 | 1 |
| Gratka | 665 | 0 | 642 | 34 | 34 | 3 | 31 | 1 |
| Nieruchomości Online | 1278 | 1 | 833 | 12 | 12 | 0 | 6 | 0 |
| Domiporta | 517 | 0 | 13 | 8 | 0 | 0 | 1 | 0 |

## Before / after Top20

Order and scores are unchanged; the table gives both versions. O = Otodom; N = Nieruchomości Online.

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

## Source distribution

All three distributions are unchanged.

| Source | Top20 before/after | Top50 before/after | Top100 before/after |
|---|---:|---:|---:|
| Otodom | 3/3 | 10/10 | 23/23 |
| OLX | 0/0 | 0/0 | 0/0 |
| Morizon | 0/0 | 1/1 | 1/1 |
| Gratka | 0/0 | 0/0 | 0/0 |
| Nieruchomości Online | 17/17 | 38/38 | 73/73 |
| Domiporta | 0/0 | 1/1 | 3/3 |

## Changes and fairness result

No Top20 entries or exits. DB 2787 rises #152 → #99 (49 → 52) on third-floor elevator evidence. Other explicit-evidence examples: DB 2518 #213 → #143 (47 → 50); DB 2690 #809 → #1215 (19 → 12) for fifth floor without elevator. Rank movement in the tied low-score tail is less informative than score movement.

The read-only representative count is 4000 → 3999; stored listing identities are untouched. Mean score 11.38 → 11.4; median remains 4. The 70s and 60s bands remain 3 and 28 candidates. Existing read-only duplicate suppression is reused unchanged.

PASS: unknown facts do not reduce personal score or confidence. Equivalent evidence gives identical effects for all six sources. Nieruchomości Online gains no Top20/50/100 share from optional-field completeness. Vague transport marketing, planned work, and annual/non-administrative payments are not positive evidence. Sparse saved evidence is left unknown; it is not invented.

## Telegram and deployment

All card paths reuse compact fact labels for fee, floor/total/elevator, one transport mode, ownership, and building condition; unknown fields are omitted. Existing buttons, navigation, and Shared Buyer handling are retained. Maximum evaluated Top20 card: 636 HTML-visible UTF-16 units.

Buyer ranking is derived on read. Deployment needs additive nullable columns and a worker restart; no stored opportunity-score rescore is needed. Existing saved Telegram snapshots retain their historical content; a newly generated Top20 uses V2. No identity, price, history, decision, event, or outbox rewrite is needed. The maintenance barrier, online backup, original-column/table fingerprints, integrity and FK checks guard production migration.

Reproducible evaluation: `python -m app.monitoring.buyer_criteria_v2 --output logs/<fresh-directory>`. Full machine-readable evaluation remains in ignored `logs/buyer_criteria_v2/final_evaluation.json`.

## Validation

The single full pytest run completed: 2,017 passed, 30 failed. The failed subset
then passed 30/30 with `PYTHON_DOTENV_DISABLED=1` for the test process and the old
floor/elevator layout assertion updated to the intended compact layout. Production
`.env` was not changed. Thus all 2,047 collected tests are verified across the full
run and targeted failure rerun. Focused buyer/condition tests passed 147; focused
enrichment/comparison tests passed 140. Ruff, pip check and git diff --check pass.
