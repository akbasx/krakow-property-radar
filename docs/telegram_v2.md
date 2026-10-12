# Telegram V2: current Top 20

Both configured buyers can send `/top20` (or `/top20@krakow_property_radar_bot` in
the shared group). The bot sends one card with a summary, inventory timestamp and
rank. Previous / Next replace that same message. Refresh rereads personal choices
and household progress; `/top20` generates fresh rankings. Older views retain their
original ordering. Navigation does not send a separate message for each listing.

Cards show price, area, price/m², location, type, parking, year, condition, outdoor
features, calibrated buyer tier/score, up to four reasons and material cautions.
Unknown parking/condition, developer finish, outside-city locality, extra parking
cost, price/ownership uncertainty, future construction and duplicate review are
explicit. Availability and an unusable listing link remain unverified. Price/area
review bounds and ownership wording reuse the existing inventory-audit criteria;
these disclosures do not change ranking or assert a market discount.

Action rows reuse the existing shared-buyer controls:

- Need info / Contacted
- Book viewing / Viewed
- Interested / Reject

Interested, Reject and Need info affect only the acting buyer. Contacted, booking
and Viewed affect the household. Booking retains the existing
`/viewing <listing-id> YYYY-MM-DD HH:MM` command in Warsaw time; the card displays
the recorded appointment explicitly in UTC. Tap Refresh after a command or an
action on another card. Forward-only household progress hides inapplicable actions.
Personal buttons remain available throughout. Unauthorized commands and callbacks
fail closed before navigation or mutation. Repeating an action preserves timestamps.

Implementation reuses the calibrated `buyer_ranking_candidates(limit=20)` order,
confirmed representatives, existing near-duplicate suppression, effective manual
facts, HTML-safe links and buyer services. Additional possible-pair cautions reuse
the buyer-ranking CLI's review context without suppressing or merging them.
Equal locality/type/price/area/room offers within the Top 20 carry a separate
"similar offer; verify distinct unit" caution. This never merges or suppresses them.
Generation first takes a short online SQLite backup and releases the production
database before ranking the copy in one consistent read-only transaction. Inventory,
enrichment and duplicate reads are batched. Pages read only the displayed property's state.

Presentation snapshots live in ignored `data/telegram_top20/<content-hash>.json`.
They contain rendered facts and listing IDs, never credentials or saved personal
choices. Atomic file replacement keeps snapshots available after a worker restart;
there is no database migration or new worker. Short navigation callbacks carry only
snapshot hash/page. Telegram HTML text is bounded to 4096 UTF-16 units and callbacks
remain below 64 bytes. The Bot API's existing sendMessage/editMessageText methods
provide delivery/navigation; previews are disabled to keep browsing compact.

Access/compliance: existing local inventory and the user-authorized official
Telegram Bot API only; no portal fetches, scraping or new source adapter. Normal
NEW/PRICE_DROP policy, thresholds, identities, family suppression, scoring and
delivery history are unchanged. Browsing does not fabricate monitoring events,
outbox entries or delivery history. **Daily Top Picks remains disabled.**

For an offline report:

```powershell
python -m app.telegram.top20 --output <report-directory>
```

Add `--send` only for an intentional one-message delivery to the configured chat.
The output includes `top20.json`, `top20.md` and, when sent, the actual Telegram
message receipt in `delivery.json`. The control worker handles its navigation.
