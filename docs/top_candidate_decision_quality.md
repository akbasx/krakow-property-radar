# Top candidate decision quality

Pure derived advice on existing BUY candidates. Ranking, eligibility, scoring weights, raw facts and Shared Buyer state are unchanged. No network access, new source adapter, external dependency or runner. Existing parking assessment, buyer tiers, secondary evidence and duplicate disclosures are reused.

## Deterministic semantics

- Existing LOW_PRIORITY → LOW_PRIORITY / SKIP_FOR_NOW (advice only).
- A useful candidate with critical uncertainty → NEEDS_VERIFICATION / VERIFY_FIRST.
- Otherwise existing STRONG_CANDIDATE → STRONG_CANDIDATE; existing WORTH_REVIEWING → VIEWING_CANDIDATE.
- Without critical uncertainty, existing REVIEW eligibility → WATCH; existing MATCH → BOOK_VIEWING.
- Critical checks: unconfirmed parking or extra parking cost, unknown unit condition or construction year, future handover, finishing/major unit work scope, major building works, existing price/scope outlier bounds, explicit restrictive legal evidence, and unknown/conflicting elevator evidence at floor 3+.
- Exact address, ownership, building condition, fee, floor, transport and garden rights are verification prompts where missing. Optional secondary unknowns alone never block viewing. KW stated does not establish ownership form.
- Priorities: critical checks first, then address, ownership, possible cross-post identity, building condition and remaining secondary checks. Up to three questions; known facts are not asked again.
- Strongest four available assessment strengths are ordered parking, budget, preferred location, condition, size, year, outdoor and secondary facts. No market-value claim is invented.
- Cautions require actual evidence. Missing facts appear in VERIFY. Existing unconfirmed/confirmed duplicate wording is retained; unconfirmed identity warnings stay visible first.
- Telegram retains rank, score, price/area, factual strip, link, short strengths/VERIFY/cautions/ASK sections and recommendation. Empty sections are omitted. Existing six buyer actions, Previous/Next/Refresh and personal/shared state semantics are unchanged.

## Current snapshot

Generated 2026-10-18T22:18:38.677361+00:00. Online SQLite backup; every table hash, listing hash and schema hash is identical after report generation. Operational evidence: `logs/candidate_decision/` (ignored).

Ranking order and scores are unchanged. All 20 have unknown unit condition in the existing assessment. Therefore every current candidate needs verification first; this is not driven by optional fee, legal or building completeness. Parking is confirmed on all 20.

Decision distribution: {'NEEDS_VERIFICATION': 20}.
Recommendations: BOOK_VIEWING 0; VERIFY_FIRST 20; WATCH 0; SKIP_FOR_NOW 0.

## Five most actionable follow-ups

No current candidate is ready for an unconditional viewing recommendation. The following are the first five ranked candidates without a price/scope outlier or future-completion concern. They are prioritized for seller verification, not a new ranking. DB 602/657 may be the same unit; both remain visible under existing ranking semantics.

| Rank | DB | Location | Price PLN | Area m² | Score | Next action |
|---:|---:|---|---:|---:|---:|---|
| 2 | 602 | Dębniki, Kraków | 679,000 | 79.58 | 70 | Verify unit condition and construction year |
| 3 | 657 | Dębniki, Kraków | 679,000 | 79.58 | 70 | Verify unit condition and construction year |
| 4 | 2876 | Kliny, Kraków | 715,000 | 63.4 | 69 | Verify unit condition |
| 5 | 2817 | Kliny, Kraków | 730,000 | 63.91 | 68 | Verify unit condition |
| 6 | 2795 | Przewóz, Kraków | 633,119 | 65.27 | 67 | Verify unit condition |

## Current Top20 decision summary

| Rank | DB | Location | Price PLN | Area m² | Score | Status | Recommendation |
|---:|---:|---|---:|---:|---:|---|---|
| 1 | 4442 | Kraków | 199,000 | 208.29 | 75 | NEEDS_VERIFICATION | VERIFY_FIRST |
| 2 | 602 | Dębniki, Kraków | 679,000 | 79.58 | 70 | NEEDS_VERIFICATION | VERIFY_FIRST |
| 3 | 657 | Dębniki, Kraków | 679,000 | 79.58 | 70 | NEEDS_VERIFICATION | VERIFY_FIRST |
| 4 | 2876 | Kliny, Kraków | 715,000 | 63.4 | 69 | NEEDS_VERIFICATION | VERIFY_FIRST |
| 5 | 2817 | Kliny, Kraków | 730,000 | 63.91 | 68 | NEEDS_VERIFICATION | VERIFY_FIRST |
| 6 | 2795 | Przewóz, Kraków | 633,119 | 65.27 | 67 | NEEDS_VERIFICATION | VERIFY_FIRST |
| 7 | 3629 | Nowa Huta, Kraków | 720,000 | 254 | 67 | NEEDS_VERIFICATION | VERIFY_FIRST |
| 8 | 4483 | Kraków | 707,292 | 65.49 | 66 | NEEDS_VERIFICATION | VERIFY_FIRST |
| 9 | 4475 | Kraków | 705,996 | 65.37 | 66 | NEEDS_VERIFICATION | VERIFY_FIRST |
| 10 | 3089 | Złocień, Kraków | 699,000 | 64.31 | 66 | NEEDS_VERIFICATION | VERIFY_FIRST |
| 11 | 3419 | Skotniki, Kraków | 735,000 | 61 | 66 | NEEDS_VERIFICATION | VERIFY_FIRST |
| 12 | 3050 | Złocień, Kraków | 670,000 | 60.76 | 65 | NEEDS_VERIFICATION | VERIFY_FIRST |
| 13 | 3150 | Wieliczka | 640,000 | 93 | 64 | NEEDS_VERIFICATION | VERIFY_FIRST |
| 14 | 3041 | Bieżanów, Kraków | 795,000 | 84.56 | 63 | NEEDS_VERIFICATION | VERIFY_FIRST |
| 15 | 1219 | Kraków | 713,841 | 65.49 | 63 | NEEDS_VERIFICATION | VERIFY_FIRST |
| 16 | 3071 | Dębniki, Kraków | 744,400 | 62.5 | 62 | NEEDS_VERIFICATION | VERIFY_FIRST |
| 17 | 2951 | Prądnik Biały, Kraków | 750,000 | 64 | 62 | NEEDS_VERIFICATION | VERIFY_FIRST |
| 18 | 2995 | Borek Fałęcki, Kraków | 730,000 | 73 | 62 | NEEDS_VERIFICATION | VERIFY_FIRST |
| 19 | 3107 | Borek Fałęcki, Kraków | 729,000 | 73 | 62 | NEEDS_VERIFICATION | VERIFY_FIRST |
| 20 | 3363 | Czyżyny, Kraków | 750,000 | 65 | 62 | NEEDS_VERIFICATION | VERIFY_FIRST |

### #1 · DB 4442

Strengths: Parking confirmed; Useful budget headroom; Useful size / layout; Garden confirmed.

Verify (priority order): CRITICAL: Condition unknown; verify interior finish; CRITICAL: Construction / completion year; CRITICAL: Price / property scope; Exact street/address; Ownership / KW; Building technical condition; Monthly administrative fee; Transport distance/time; Garden rights.

Cautions: Price/area outlier: verify full price and ownership scope.

Seller questions: What is the actual unit condition? What is the construction and completion year? Does this price buy the entire property, and what is included?

### #2 · DB 602

Strengths: Parking confirmed; Useful budget headroom; Preferred Kraków area; Useful size / layout.

Verify (priority order): CRITICAL: Condition unknown; verify interior finish; CRITICAL: Construction / completion year; Exact street/address; Ownership / KW; Possible cross-post / duplicate; Building technical condition; Monthly administrative fee; Floor; Transport distance/time.

Cautions: Similar offer: DB 657; possible same unit — verify (not confirmed).

Seller questions: What is the actual unit condition? What is the construction and completion year? What is the exact street/address?

### #3 · DB 657

Strengths: Parking confirmed; Useful budget headroom; Preferred Kraków area; Useful size / layout.

Verify (priority order): CRITICAL: Condition unknown; verify interior finish; CRITICAL: Construction / completion year; Exact street/address; Ownership / KW; Possible cross-post / duplicate; Building technical condition; Monthly administrative fee; Floor; Transport distance/time.

Cautions: Similar offer: DB 602; possible same unit — verify (not confirmed).

Seller questions: What is the actual unit condition? What is the construction and completion year? What is the exact street/address?

### #4 · DB 2876

Strengths: Parking confirmed; Useful budget headroom; Preferred south/southwest Kraków location; Built 2026.

Verify (priority order): CRITICAL: Condition unknown; verify interior finish; Ownership / KW; Building technical condition; Monthly administrative fee; Transport distance/time.

Cautions: Area only just above minimum.

Seller questions: What is the actual unit condition? What is the ownership form and is there a separate KW? What building repairs are completed or planned?

### #5 · DB 2817

Strengths: Parking confirmed; Useful budget headroom; Preferred south/southwest Kraków location; Built 2026.

Verify (priority order): CRITICAL: Condition unknown; verify interior finish; Ownership / KW; Building technical condition; Monthly administrative fee; Transport distance/time.

Cautions: Area only just above minimum.

Seller questions: What is the actual unit condition? What is the ownership form and is there a separate KW? What building repairs are completed or planned?

### #6 · DB 2795

Strengths: Parking confirmed; Useful budget headroom; Useful size / layout; Built 2025.

Verify (priority order): CRITICAL: Condition unknown; verify interior finish; Ownership / KW; Building technical condition; Monthly administrative fee; Transport distance/time.

Cautions: None evidenced.

Seller questions: What is the actual unit condition? What is the ownership form and is there a separate KW? What building repairs are completed or planned?

### #7 · DB 3629

Strengths: Parking confirmed; Useful budget headroom; Useful size / layout.

Verify (priority order): CRITICAL: Condition unknown; verify interior finish; CRITICAL: Construction / completion year; CRITICAL: Price / property scope; Ownership / KW; Building technical condition; Monthly administrative fee; Transport distance/time.

Cautions: Price/area outlier: verify full price and ownership scope; Confirmed duplicate representative (2 sources).

Seller questions: What is the actual unit condition? What is the construction and completion year? Does this price buy the entire property, and what is included?

### #8 · DB 4483

Strengths: Parking confirmed; Useful budget headroom; Useful size / layout; Built 2026.

Verify (priority order): CRITICAL: Condition unknown; verify interior finish; Ownership / KW; Possible cross-post / duplicate; Building technical condition; Monthly administrative fee; Transport distance/time.

Cautions: Likely duplicate (not confirmed): DB 4456, 4475.

Seller questions: What is the actual unit condition? What is the ownership form and is there a separate KW? Is this the same unit as the other advertised offer?

### #9 · DB 4475

Strengths: Parking confirmed; Useful budget headroom; Useful size / layout; Built 2026.

Verify (priority order): CRITICAL: Condition unknown; verify interior finish; Ownership / KW; Possible cross-post / duplicate; Building technical condition; Monthly administrative fee; Transport distance/time.

Cautions: Likely duplicate (not confirmed): DB 4422, 4483.

Seller questions: What is the actual unit condition? What is the ownership form and is there a separate KW? Is this the same unit as the other advertised offer?

### #10 · DB 3089

Strengths: Parking confirmed; Useful budget headroom; Built 2023.

Verify (priority order): CRITICAL: Condition unknown; verify interior finish; CRITICAL: Elevator on higher floor; Ownership / KW; Possible cross-post / duplicate; Building technical condition; Monthly administrative fee; Transport distance/time.

Cautions: Likely duplicate (not confirmed): DB 4142; Area only just above minimum.

Seller questions: What is the actual unit condition? Is there an operating elevator to this floor? What is the ownership form and is there a separate KW?

### #11 · DB 3419

Strengths: Parking confirmed; Useful budget headroom; Preferred south/southwest Kraków location; Built 2026.

Verify (priority order): CRITICAL: Condition unknown; verify interior finish; Ownership / KW; Building technical condition; Monthly administrative fee; Transport distance/time.

Cautions: Area only just above minimum.

Seller questions: What is the actual unit condition? What is the ownership form and is there a separate KW? What building repairs are completed or planned?

### #12 · DB 3050

Strengths: Parking confirmed; Useful budget headroom; Built 2026.

Verify (priority order): CRITICAL: Condition unknown; verify interior finish; Ownership / KW; Possible cross-post / duplicate; Building technical condition; Monthly administrative fee; Transport distance/time.

Cautions: Likely duplicate (not confirmed): DB 990; Area only just above minimum.

Seller questions: What is the actual unit condition? What is the ownership form and is there a separate KW? Is this the same unit as the other advertised offer?

### #13 · DB 3150

Strengths: Parking confirmed; Useful budget headroom; Useful size / layout; Built 2025.

Verify (priority order): CRITICAL: Condition unknown; verify interior finish; Ownership / KW; Possible cross-post / duplicate; Building technical condition; Monthly administrative fee; Transport distance/time.

Cautions: Likely duplicate (not confirmed): DB 824; Reported locality outside Kraków: Wieliczka; verify distance/value.

Seller questions: What is the actual unit condition? What is the ownership form and is there a separate KW? Is this the same unit as the other advertised offer?

### #14 · DB 3041

Strengths: Parking confirmed; Useful budget headroom; Useful size / layout; Built 2023.

Verify (priority order): CRITICAL: Condition unknown; verify interior finish; CRITICAL: Elevator on higher floor; Ownership / KW; Possible cross-post / duplicate; Building technical condition; Monthly administrative fee; Transport distance/time.

Cautions: Likely duplicate (not confirmed): DB 77, 478.

Seller questions: What is the actual unit condition? Is there an operating elevator to this floor? What is the ownership form and is there a separate KW?

### #15 · DB 1219

Strengths: Parking confirmed; Useful budget headroom; Useful size / layout; Garden confirmed.

Verify (priority order): CRITICAL: Condition unknown; verify interior finish; CRITICAL: Completion / handover; Ownership / KW; Possible cross-post / duplicate; Building technical condition; Monthly administrative fee; Transport distance/time; Garden rights.

Cautions: Likely duplicate (not confirmed): DB 1190; Future advertised construction year; verify completion/handover.

Seller questions: What is the actual unit condition? Is construction complete and when is handover? What is the ownership form and is there a separate KW?

### #16 · DB 3071

Strengths: Parking confirmed; Useful budget headroom; Preferred Kraków area.

Verify (priority order): CRITICAL: Condition unknown; verify interior finish; CRITICAL: Elevator on higher floor; Ownership / KW; Building technical condition; Monthly administrative fee; Transport distance/time.

Cautions: Area only just above minimum.

Seller questions: What is the actual unit condition? Is there an operating elevator to this floor? What is the ownership form and is there a separate KW?

### #17 · DB 2951

Strengths: Parking confirmed; Useful budget headroom; Built 2024.

Verify (priority order): CRITICAL: Condition unknown; verify interior finish; Ownership / KW; Building technical condition; Monthly administrative fee; Transport distance/time.

Cautions: Area only just above minimum.

Seller questions: What is the actual unit condition? What is the ownership form and is there a separate KW? What building repairs are completed or planned?

### #18 · DB 2995

Strengths: Parking confirmed; Useful budget headroom; Preferred south/southwest Kraków location; Useful size / layout.

Verify (priority order): CRITICAL: Condition unknown; verify interior finish; CRITICAL: Elevator on higher floor; Ownership / KW; Possible cross-post / duplicate; Building technical condition; Monthly administrative fee; Transport distance/time.

Cautions: Likely duplicate (not confirmed): DB 1000; Older building (1920).

Seller questions: What is the actual unit condition? Is there an operating elevator to this floor? What is the ownership form and is there a separate KW?

### #19 · DB 3107

Strengths: Parking confirmed; Useful budget headroom; Preferred south/southwest Kraków location; Useful size / layout.

Verify (priority order): CRITICAL: Condition unknown; verify interior finish; CRITICAL: Elevator on higher floor; Exact street/address; Ownership / KW; Possible cross-post / duplicate; Building technical condition; Monthly administrative fee; Transport distance/time.

Cautions: Likely duplicate (not confirmed): DB 966; Older building (1950); Confirmed duplicate representative (2 sources).

Seller questions: What is the actual unit condition? Is there an operating elevator to this floor? What is the exact street/address?

### #20 · DB 3363

Strengths: Parking confirmed; Useful budget headroom; Useful size / layout; Built 2025.

Verify (priority order): CRITICAL: Condition unknown; verify interior finish; Exact street/address; Ownership / KW; Building technical condition; Monthly administrative fee; Transport distance/time.

Cautions: None evidenced.

Seller questions: What is the actual unit condition? What is the exact street/address? What is the ownership form and is there a separate KW?

## Validation

Focused tests: 76 passed. Includes status/recommendation semantics, critical versus secondary unknowns, known facts excluded from questions, KW caution, legal conflict, developer standard, major works, elevator/fee/scope flags, parking affordability, source parity across all six sources, HTML/Unicode/message limits, snapshot read-only behavior, all six buyer actions and navigation/Shared Buyer persistence. Full pytest suite: 2160 passed in 653.87 seconds, run once. Ruff, pip check and git diff --check passed. Deployment health evidence is retained in the ignored operation directory.
