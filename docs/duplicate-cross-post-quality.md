# Duplicate / cross-post quality

Scope: ranking presentation only, based on a disposable SQLite online backup of
4,511 current listings at 2026-10-18 19:29:36 UTC, base d683aa9. No portal requests,
source adapters, identity migration, cluster rebuild or scoring changes. Existing
performance reports and the 18 October source-bias/parser-parity audits were reused.
Private audit files remain outside Git in `duplicate-quality` beside production.

## Finding and change

Source identity remains `(source, source_listing_id)` plus existing unambiguous
aliases. Confirmed representatives still use existing raw completeness, freshness
and stable ID rules. Persisted assignment returns existing membership immediately;
subsequent evidence enrichment can therefore leave genuine cross-posts in separate
clusters. The old presentation guard discovers only POSSIBLE cross-source pairs,
so misses current EXACT/PROBABLE pairs and same-source reposts. Conversely a score
of 75 can arise from price/area/rooms alone and hide uncertain units.

Recommendation presentation now checks current eligible, effective representations
using the existing matcher, with additional conservative evidence requirements:

- Cross-source: exact price and area, same normalized street and known floor,
  existing auto-cluster eligibility, and no contradictory known amenities or total
  floors. District/floor alone is insufficient.
- Same-source: exact price/area/title/location/full description; matching known
  floor, total floors and construction year; non-primary market and construction
  more than two years before both observations. Existing same-source POSSIBLE
  assessment is also mandatory. Similar developer units remain separate.
- Transaction conflicts reject either case. Existing property/city/room/year/street
  conflicts still apply. Complete-link and ambiguous-group protection are reused;
  a bridge cannot combine two incompatible members.

Groups use existing completeness/freshness/stable-ID representative selection on
their own effective facts. The winner retains its own score and sorted position;
it does not inherit another advert's higher score. Alternate IDs remain attached
as presentation context. No facts are pooled or moved, no canonical enrichment or
buyer-decision owner changes, and all original listings/URLs/prices remain intact.
Market-context sensitivity grouping retains its prior semantics. Historical
performance tests explicitly retain their historical presentation policy; dedicated
new tests exercise the current policy, including enriched split clusters.

## Fixed-snapshot before / after

Duplicate counts mean **extra slots** in groups meeting the above strong-evidence
rule, not every similar offer and not externally verified property ownership.

| Metric | Before | After |
| --- | ---: | ---: |
| Persisted clusters | 4,193 | 4,193 |
| Persisted multi-member clusters | 236 | 236 |
| Current-matcher valid / stale multi-member clusters | 235 / 1 | 235 / 1 |
| Top20 extra duplicate slots | 0 | 0 |
| Top50 extra duplicate slots | 1 | 0 |
| Top100 extra duplicate slots | 3 | 0 |

The stale cluster is 107; this phase does not rebuild persisted ownership.
The inventory contains 211 conservative current-evidence groups; these are
read-only assessments, not 211 new persisted or externally confirmed clusters.

| Source | Top20 before/after | Top50 before/after | Top100 before/after |
| --- | ---: | ---: | ---: |
| Otodom | 3 / 3 | 9 / 10 | 22 / 23 |
| Nieruchomości Online | 17 / 17 | 38 / 38 | 72 / 73 |
| Morizon | 0 / 0 | 1 / 1 | 2 / 1 |
| Gratka | 0 / 0 | 1 / 0 | 1 / 0 |
| Domiporta | 0 / 0 | 1 / 1 | 3 / 3 |
| OLX | 0 / 0 | 0 / 0 | 0 / 0 |

Bieżanowska DB1388/2092/3189 have exact price 695,000, 60 m², two rooms,
matching street, first floor and two total floors, with mutually corroborating
property text. They previously occupied ranks 50/49/96. Richer DB3189, which
also records construction year, now represents all three at rank 94.
DB1348/4445 have identical advertised 720,000 / 64 m² / three rooms,
Osiedle Oświecenia title and description, 3/4 floor and 1990 construction;
fresher DB4445 represents them at 56 (previously 57/59).
DB163 reappears at 30 because weak similarity alone no longer hides it.
DB3216/3289 enter at 99/100. Overlapping listings' buyer scores are unchanged.
Top20 is unchanged.

DB602/657 stay at 2/3: distinct titles and conflicting visible Skotniki/Tyniec
locations, no street/floor/year evidence. Equal 679,000 / 79.58 m² / five rooms
does not justify merging. Other review-only cases include near-equal developer
units DB87/565/1228, DB1260 and related variants, DB4475/4483, and DB3265/3386
with similar snippets but different prices. Their physical identity is unresolved.

## Operational preservation

This is a code-only deployment via the existing maintenance barrier. No production
SQL repair is required. Raw rows, URLs, prices, enrichment, scoring weights, buyer
decisions, Shared Buyer, Telegram V2 and NEW/PRICE_DROP policy are unchanged.
Daily Top Picks remains disabled. No synthetic Telegram event is generated.
Validation logs, checksums, task policy and production health proofs are retained
in the external audit directory. Buyer Criteria V2 is outside this phase.
