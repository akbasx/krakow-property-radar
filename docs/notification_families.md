# Telegram notification families

The normal hard-filter, buyer-tier, selective WORTH (including its 60-point
floor), and meaningful PRICE_DROP gates run first. All accepted observations
and price transitions persist before this final notification layer.

Families are transient complete-link groups, requiring the existing strongest
same-source POSSIBLE evidence (score at least 75): identical normalized title
and first-line visible location, same rooms, area within 0.2 m², price within
1%, and no known floor/address/year/parking/outdoor conflicts. Additionally,
titles need at least three non-generic terms and location at least three distinct
comma components, with a specific street/neighbourhood component before the city.
Transaction/market type and known condition/elevator/neighbourhood/
garden legal status/size must also agree. Different known floors, outdoor
availability, parking, rooms, substantial area or price remain separate.
Cross-source pairs and members sharing a confirmed cluster are excluded.
No cluster, source ID, follow-up identity or listing row is changed by this layer.

Eligible members in a batch are ordered by buyer tier, buyer score, confidence,
existing completeness score, confirmed parking, location class, known positive
outdoor facts, price/m², price, then stable DB/source ID. Sends happen only after
the whole batch's observations have persisted. A failed send does not count as
a delivered representative; the existing pending-outbox retry protocol remains.

Successful outbox deliveries (`listing_id`, `DELIVERED`, `delivered_at`) are the
authoritative 24-hour history. PENDING/failed attempts do not start cooldown.
There is no new table or migration. Suppression reasons, including representative
ID and family size, are returned in policy skips and printed into the existing
runner log; suppressed siblings create no outbox intent. Re-importing an
unchanged sibling remains UNCHANGED; cooldown expiry only permits a subsequently
eligible NEW or meaningful PRICE_DROP, never invents an event.

Outbox history does not contain immutable buyer/fact snapshots. Comparisons
therefore use **current effective inventory facts/assessments** of both listings,
not guessed delivery-time buyer scores. A recently delivered listing whose
facts materially diverge leaves the family; an option no longer useful cannot
hide a better option. This can allow extra alerts after inventory changes,
which is preferable to hiding distinct choices. Only siblings are gated; a
meaningful drop on the same listing keeps its existing policy behavior.

A sibling can break cooldown with a higher tier, or with no worse tier/score/
confidence and (a) at least 10 more buyer points (the existing recommendation
resend margin on a 0–100 scale), (b) newly confirmed parking/outdoor/elevator
compared with an unknown fact, or (c) a lower current asking price by at least
max(3,000 PLN, 0.5% of the representative's asking price), also lower per m².
A PRICE_DROP against the sibling's own earlier price alone is insufficient.
Price comparisons use Decimal and describe asking prices, not market value.
Known contradictory facts prevent grouping rather than needing an exception.

`python -m app.monitoring.notification_family_audit --days 30` opens SQLite
in mode=ro and simulates eligible NEW events and successful deliveries only in
memory. Its before/after counts describe that scenario, not actual pending
messages or an instruction to resend existing inventory. Counts in Telegram
are omitted because complete-link partitions and unknown facts cannot prove
an exact project/unit count.
