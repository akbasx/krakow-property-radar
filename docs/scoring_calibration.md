# Purchase scoring calibration

The existing opportunity and buyer scorers use the same factual priorities.
Eligibility remains sale, apartment/house, price at most 900,000 PLN, area at
least 60 m², and required property parking. Explicit parking absence rejects.
Approximate locality classification and distance-verification cautions remain;
no exact radius or neighborhood quality is invented.

| Signal | Points |
| --- | --- |
| Budget headroom, including quoted parking | Up to 18, continuous; capped at 200,000 PLN headroom |
| Useful size above minimum | Up to 12, diminishing returns; no additional price/m² bonus |
| Kraków / approximate nearby locality | 14 / 6 |
| Listed preferred area / explicit southern or southwestern locality | +8 / +4, mutually exclusive |
| Confirmed property parking | +24 |
| Required parking unknown | −8; maximum opportunity/personal score 64 |
| Explicit finished/modern/fully renovated | +14 |
| Developer standard / major renovation | −12 / −24 |
| Completed construction from 2015 onward | +8 |
| Garden / terrace / balcony | +6 / +4 / +2; combined maximum 8 |

Room count is unrestricted and earns no separate bonus. Condition is never
inferred from age. A year after the source observation year earns no age bonus
and produces a completion caution. Confidence and evidence-backed market context
retain their existing separate adjustments; market context is only a small
tie-breaker. Unknown condition, developer finish, future construction and
unclassified distance cannot produce a STRONG_CANDIDATE label. They can still be
worth reviewing. Score/tier thresholds remain 65 and 80.

Parking affordability reads existing bounded, parking-linked text only.
Mandatory quoted charges enter the hard budget cap. Optional charges remain
optional: scoring uses the total if parking is selected, and an over-budget
option requires REVIEW. Conflicting/unquoted extra charges require a quote and
cannot silently be treated as free. Included parking does not add the property's
price again. The 1 PLN promotion and optional 100,000 PLN garage remain quoted
as stated, with no listing-fact or description overwrite. Public/street/nearby
parking alone does not establish property parking. No renovation-cost estimate
or external price is fabricated.

Rescoring retains the existing repository method that writes only six derived
columns. It now resolves verified manual facts once, with the same canonical
ownership helpers as buyer ranking. Those overlays are never persisted into raw
listing facts. Clusters, identities, source adapters, delivery policy, buyer
decisions and scoring-profile configuration are unchanged.

Access/compliance: production analysis uses an SQLite-aware local backup and
read-only queries. No marketplace fetch, extraction adapter, login, scraping or
notification call is added. Southern locality labels are buyer preferences,
supported by the city's [Skotniki/Dębniki map](https://www.bip.krakow.pl/?dok_id=14747&metka=1&sub_dok_id=14747)
and [Łagiewniki–Borek Fałęcki district description](https://dzielnica9.krakow.pl/o-dzielnicy/);
they are not quality judgments or calculated distances.
