# Telegram V2 launch readiness

Prepared on 2026-10-05 from `origin/main` at
`2a85b9b63232f6875dc541686cc095e5ee045404`, in
`D:\Projects\krakow-property-radar\worktrees\telegram-v2`, branch
`plan/telegram-v2-launch`. Preparation only: this branch does not implement a
launcher, sender, deletion tool, history reset, migration, or worker management.
The independent correctness, ranking, clustering and operations branches were
not read for implementation code or modified. No production database was opened;
schema findings come from ORM/bootstrap code and temporary SQLite tests, not
production row counts. Fetch/prune, worktree inventory and clean status verified
the isolated checkout before changes.

## Current lifecycle and evidence

There are two distinct outbound paths. Recommendation creation is not a mandatory
pre-send stage of a normal NEW/PRICE_DROP alert.

1. `app/monitoring/service.py`, `app/database/repository.py` and
   `app/monitoring/gmail_runner.py`: normalized source observation is hard-filtered,
   assessed/scored, persisted under source identity, compared with the previous
   observation, and assigned duplicate context. Actual price transitions go into
   `price_history`; latest scores/reasons/cautions live on `listings`. Buyer and
   market assessments in monitoring results are transient. Accepted observations
   persist before batch family delivery selection.
2. `app/events/detector.py`: no earlier identity yields NEW; a lower price yields
   PRICE_DROP; equal price yields UNCHANGED even if other facts changed. These
   event objects are transient, not a complete event journal.
3. `app/telegram/policy.py`: MATCH/REVIEW, NEW/PRICE_DROP, buyer usefulness and
   selective WORTH gates run. Confirmed cross-source NEW is suppressed. Meaningful
   drops require at least max(3,000 PLN, 0.5% of the earlier asking price).
4. `app/telegram/notification_family.py` and `_deliver_family_candidates` in the
   Gmail runner: eligible siblings are grouped/suppressed using existing family
   rules and recent successful outbox history. Suppression explanations are
   transient runner results/logs; suppressed siblings do not create an intent.
5. `TelegramNotificationService.prepare`, `TelegramMessageFormatter`, optional
   `TitleTranslationService`: render current HTML; translation may be cached on
   a listing. The runner persists a unique event-key intent with rendered HTML
   before sending. Keyboard payload is generated separately from current state.
6. `TelegramClient.send_message`: configured chat, HTML text, link-preview setting
   and reply markup go to official `sendMessage`. `_post` validates and returns
   the response internally; `send_message` discards it, including Telegram IDs.
7. `record_notification_attempt`: attempts/error/last-attempt timestamp are stored;
   success marks DELIVERED and delivered_at. Pending intents are retried using the
   saved body and newly generated keyboard. An eligible delivered alert may also
   append a recommendation via `record_delivery`; this is opportunity/category
   gated and is not a row for every alert.
8. Alternative Top Picks path (`app/monitoring/top_picks.py`,
   `RecommendationService.candidates/send`): inventory → existing representative
   reduction → last-seen age gate → effective facts/hard filters/market/buyer
   ranking → opportunity categories/history improvement gate → possible-duplicate
   presentation suppression → recommendation formatter → direct send → delivered
   recommendation snapshot. This path bypasses the durable notification outbox.
9. `app/telegram/controls.py` and `control.py`: `fu:<listing-id>:<action>` callbacks
   resolve durable property follow-up identity. Authorized actions commit legacy
   personal/shared state or migrated per-buyer decisions; keyboard refresh uses
   chat/message IDs from that inbound callback only. Acknowledgement/edit failure
   does not undo the committed decision. `/viewing` and `/viewed` also update shared
   workflow. `telegram_control_state` stores the last processed update checkpoint.

No existing send path provides atomic delivery across Telegram and SQLite. A send
success followed by a timeout or failed DB commit can leave uncertainty and a
retry can repeat a message. Top Picks also lacks a durable pre-send intent.

## Persisted versus transient message state

Evidence: `app/database/models.py`, explicit `initialize_database` in
`app/database/config.py`, repository enqueue/attempt methods, recommendation
`record_delivery/send`, Telegram client and control callback handling.

| Question | Definitive answer on this base |
| --- | --- |
| Exact rendered body stored? | YES for runner alert intents: `notification_outbox.rendered_message`, including delivered rows. NO for direct Top Picks or control replies. A PENDING body is not proof of delivery. |
| Telegram message_id stored? | NO. The client drops sendMessage results. Callback message IDs are transient. `backfill_receipts.message_id` identifies Gmail email, not Telegram. |
| Telegram chat_id stored? | NO delivery mapping in SQLite. Destination is local Telegram settings/environment; callback chat IDs are transient. Per-buyer telegram_user_id is a user identity, not a chat ID. |
| Recommendation rows stored? | YES: listing_id, recommended_at, opportunity score, tier, price, feature-name JSON. No buyer-score or full rendered-body snapshot. |
| NEW / PRICE_DROP events stored? | Partial: only enqueued intents retain event_type/event_key. Price transitions persist separately. No full journal of suppressed/rejected/unchanged observations. |
| Outbox payloads stored? | HTML text + event identity/type/status/attempts/times/error. No complete sendMessage JSON, reply_markup, destination, Telegram response or full immutable fact snapshot. |
| Delivery timestamps? | Outbox delivered_at and recommendation recommended_at, independently. Not Telegram server timestamps. |
| Ranking snapshots? | Partial opportunity data on recommendations; current opportunity data on listings. Buyer ranking/personal scores, confidence, inventory order and market context are recomputed. No complete delivery-time ranking snapshot. |
| Button/decision state separate? | YES: follow-ups, notes, evaluations, personal decisions and migration receipt. The actual historical keyboard/callback payload is not journaled. |
| Exact historical reconstruction? | Saved outbox HTML can be recovered exactly. A complete historical message with original keyboard/destination/server metadata cannot. Top Picks text cannot be reconstructed exactly from changing facts/formatters/translation/ranking. |
| Can old messages be identified for deletion? | NO reliable chat_id/message_id pair is persisted. DB IDs, event keys, Gmail IDs and update checkpoints are not Telegram message IDs. |

## What manual Telegram cleanup removes

Telegram chat messages and their visible keyboards are Telegram-only state.
Removing them does not call the application's state mutators. It leaves source
listing identities/aliases, price history, clusters, origin/seen timestamps,
enrichment and translation cache, current scores, delivered and pending outbox
rows, recommendation snapshots, interested/rejected/need-info choices, contact and
appointment/viewed state, notes, viewing evaluations, Shared Buyer decisions and
migration receipt, Gmail receipts and polling checkpoint intact.

Deleting chat history does not turn inventory into NEW, clear cooldowns, cancel
PENDING retries or regenerate Top Picks. Old queued callbacks remain an operator
concern; do not reset polling checkpoints and accidentally replay old actions.
Cleanup scope is chosen in Telegram by the user; removing one's private view is
not proof that every participant's shared view was cleared.

## V1 → V2 state policy options

Preserve keeps authoritative rows; Archive means a verified immutable backup or
export with provenance, not deletion. Reset means an explicitly approved change
to machine/buyer state; Recompute means final logic applied to facts without
discarding source identities. Reset is not needed for visual cleanup.

| Category | Preserve / Archive / Reset / Recompute options | Safest default |
| --- | --- | --- |
| Listings, source IDs, aliases, origins | Preserve; archive snapshot; reset would lose inventory; recompute assessments only | Preserve all identities and observations |
| Price history | Preserve; archive snapshot; reset loses market transitions; never fabricate past prices | Preserve |
| Clusters | Preserve; archive membership/evidence; approved reconciliation can recompute derived membership; reset risks follow-up context | Preserve until final correctness audit; review reconciliation and tracked identities |
| NEW/PRICE_DROP history | Preserve partial intents + price history; archive; reset risks NEW flood; old events cannot be fully recomputed | Preserve; baseline V2 inventory separately |
| Outbox/deliveries | Preserve delivered rows; archive prelaunch snapshot; review old PENDING intents individually; reset undermines suppression | Preserve; future explicit disposition of stale pending rows before resume |
| Recommendation history | Preserve snapshots; archive V1; optional future launch-generation namespace; resetting cooldown rows causes repeats | Preserve V1 audit/history; initial launch bypasses history only in its separate manifest |
| Interested / Reject / Need info | Preserve; archive; reset/reopen only specific approved personal decisions; do not infer history from timestamps | Preserve; legacy global rejects excluded; migrated personal rejects retain no-veto semantics pending product review |
| Contacted | Preserve or archive; reset falsely says uncontacted; not machine-recomputable | Preserve |
| Viewing bookings | Preserve appointment timestamps; archive; reschedule/cancel only deliberately | Preserve |
| Viewed | Preserve including viewed_at; archive; never recompute an actual visit from score | Preserve |
| Notes/evaluations | Preserve original buyer text/evaluations; archive; reset destroys valuable observations | Preserve |
| Shared Buyer | Preserve rows/receipt if already present; archive; explicit migration/activation only; consensus recomputed from configured active buyers | Preserve existing state; do not activate or assign users implicitly |
| Telegram messages | Preserve or manual export; manually clear approved context; API reset not reliably available; content preview recomputed | User performs manual cleanup only after final go/no-go |

Approval is required for chat cleanup scope, any archive-and-remove/reset, old
PENDING intent disposition, explicit reopening of rejections, Shared Buyer
activation/migration and ownership/authorized identities. Proposed preservation
is the default, not permission to change production tables.

## Top-20 contract and representative rule

`RecommendationService.launch_inventory_candidates(now=..., excluded=...)` is an
additive read interface. `_assess_record` is shared with ordinary recommendations:
effective manual facts → existing hard filter → existing opportunity scorer →
existing market service → existing buyer assessor. Ordinary age/history/category,
ordering and possible-duplicate behavior remain unchanged. Performance branches
can later replace these internals; the preview never copies scoring or clustering.

For a fixed SQLite snapshot, final profile, implementation and aware reference
timestamp, the launch preview:

1. Assesses every inventory source row, including SEEDED and old observations;
   excludes model-invalid data, hard filter rejects and future seen timestamps.
   Invalid data in a cluster's existing effective-fact resolver can also exclude
   valid siblings; exclusions must be reviewed, never silently repaired.
2. Uses final criteria and effective parking/year/condition/address/location facts
   through existing services. Explicit no-parking is hard-rejected when parking
   is required; unknown is REVIEW, never converted to confirmed parking. Existing
   apartment/house assessments are used; no invented quotas or scoring weights.
3. Keeps useful STRONG/WORTH candidates; does not pad with LOW_PRIORITY to reach
   20. Preserves legacy global rejection. Migrated personal rejects are disclosed
   without imposing a new Shared Buyer veto. Ambiguous joined tracked follow-ups
   are excluded and flagged.
4. Groups only persisted EXACT/PROBABLE confirmed cluster memberships. A POSSIBLE
   relationship alone cannot suppress a slot. No identities or clusters change.
5. Proposed launch representative: best existing buyer priority (ranking score,
   then personal score); among equivalent priorities prefer a locally usable URL;
   then call existing `select_representative` on effective facts (completeness,
   last-seen freshness, lowest stable DB ID). No source reliability or recency
   weights are invented. URL usability is syntactic/local canonicalization only,
   never a reachability claim. A higher-score broken-link representative remains
   visible as a blocker: resolve it or explicitly approve a policy change.
6. Orders winners with `RecommendationService.order_candidates`, which delegates
   to the existing final ranking key, and selects at most 20. That key currently
   uses ranking score, personal score, MATCH before REVIEW, city, preferred area,
   latest seen, stable DB/source identity. Equal outputs are deterministic.

The existing general representative rule uses completeness before freshness/ID
and selects before eligibility/scoring. Score-first and usable-link tie handling
are a proposed launch-specific rule requiring product approval; no production
representative/business semantics change on this branch. Confirmed membership is
trusted, not re-inferred. A stale/conflicting cluster correctness audit is a gate.

## Read-only preview workflow

Use a verified offline backup and the final integration code/profile. Example
timestamp uses Warsaw's offset on 2026-10-05; choose the actual review timestamp.

```powershell
.\.venv\Scripts\python.exe -m app.monitoring.telegram_v2_launch preview --database 'D:\Backups\property_radar-pre-v2.db' --profile config/search_profile.yaml --as-of '2026-10-05T14:00:00+02:00' --format json
.\.venv\Scripts\python.exe -m app.monitoring.telegram_v2_launch preview --database 'D:\Backups\property_radar-pre-v2.db' --profile config/search_profile.yaml --as-of '2026-10-05T14:00:00+02:00' --format markdown
```

Only stdout is produced. Save it to a new report file if needed, never redirect
over the supplied database. Required inputs have no production path fallback.
SQLite URI mode=ro plus query_only prevent writes; a single explicit transaction
pins all inventory/state reads. No bootstrap, migration, scoring cache persistence,
outbox enqueue, history reset, translation provider, buyer settings or Telegram
client is called. Benchmark settings are existing defaults, supplied explicitly
without dotenv; output records that choice and a profile hash. If deployment uses
other benchmark settings, matching them in the final adapter is a launch gate.
Read-only WAL opens may depend on existing sidecar permissions; do not use
immutable mode against a live WAL and miss committed inventory. Offline verified
backups avoid that uncertainty. Missing/incompatible schema fails; no auto-upgrade.

JSON/Markdown include selected IDs, final assessment evidence, effective
presentation facts, current formatter HTML, stale/parking/URL warnings, confirmed
suppression decisions, excluded IDs/reasons and approval backlog. Cached valid
translations may appear; uncached titles are not externally translated. Configured
buyer keyboards are deliberately unresolved; their exact authorized buyer context
and follow-up identity must be verified at launch. `launch_ready` is always false:
the tool cannot certify external integration, URL reachability or approvals.

Tests use temporary synthetic SQLite and guard HTTP/Telegram/settings access,
audit SELECT/PRAGMA/BEGIN-only SQL, compare bytes and repeated results, and probe
read-only write rejection. No production metrics or actual Top 20 are claimed.

## Mandatory launch gates

All require recorded evidence; preview warnings are not automatically approvals.

- Final integration commit passes full tests/lint/dependency checks, with reviewed
  correctness, buyer-ranking performance and cluster-performance branches merged
  and deployed. No launch against an intermediate ranking version.
- Verified production backup: consistent SQLite backup including WAL contents,
  integrity_check and foreign_key_check, restore rehearsal in an isolated copy,
  configuration/version provenance and access to recovery artifact.
- Data remediation complete; enrichment pass complete or explicitly accepted;
  final scoring calibration, buyer criteria and market benchmark settings approved.
- Shared Buyer enable/defer decision recorded; if enabled, explicit primary/allowed
  buyers, chat access, migration receipt and ambiguous legacy decisions reviewed.
- Final cluster audit passed; at most one Top-20 representative per confirmed
  property; possible overlaps manually reviewed without automatic identity merging.
- Every selected URL manually verified; no missing/broken URL where a better
  eligible source exists without explicit representative policy review.
- No invalid price/area/room or source extraction anomaly among selected properties;
  model positivity is insufficient to certify plausible extracted values.
- Parking semantics verified, including manual evidence, unknowns and costs;
  condition/year/location conflicts and old observations reviewed.
- No duplicate flood: old PENDING rows reviewed, V2 baseline and delivery ledger
  implemented/tested, cross-source/cooldown behavior checked on an offline copy.
- Dry-run manifest and expected HTML/buttons manually approved; final manifest
  generated from the same facts/profile/code used at delivery, stale preview rejected.
- Telegram cleanup scope and V1/V2 preservation/reset policy explicitly approved.
- Future delivery implementation has resumable launch generation/event keys,
  recorded body/destination/message IDs, and fail-closed uncertain-send handling.

## Focused presentation backlog

Audit concerns on this base, not claims about specific production messages:

- Source labels and safe canonical links already share `source_label/listing_link`
  in both active formatters; keep that. CLI/raw source identities differ by design.
  Opaque Otodom trackers and missing offer IDs produce “Listing link unavailable”.
- Both compact headings present buyer ranking /100 without explicitly naming it;
  stored recommendations retain opportunity score/tier, which is a different metric.
  Approve one buyer-score label and keep opportunity score diagnostic in the preview.
- Current recommendation fact strip omits unknown parking, while alert REVIEW
  fact strip shows unknown; unknown year/condition are not always explicit. Ensure
  unknowns survive caution truncation, particularly required parking and finish.
- Compact market context omits numeric sample size and sensitivity figures used
  in reports, although it retains evidence quality/caveat. Decide whether to show
  n/coverage and distinguish asking-inventory evidence from transaction valuation.
- Rank is absent from compact sent messages. Preview rank is launch order, not the
  legacy pre-filter inventory rank or a permanent rank for that property.
- Direct Top Picks and alerts can both send one property; send/DB commit failures
  can duplicate historical messages. Presentation cleanup cannot fix this mechanism.
- Resolve keyboards against preserved state; a property already CONTACTED/VIEWED
  must not look operationally NEW because its chat history was cleared.

No final copy was changed. Obsolete unreachable formatter branches should not be
treated as active presentation; cleanup is a separate small maintenance task.

## After-launch decision inbox: current support and gaps

| Desired behavior | Existing support | Later work |
| --- | --- | --- |
| Genuinely new strong candidates | NEW, hard/buyer/selective-WORTH gates; confirmed cross-source NEW suppression | Tie launch baseline to useful-candidate history across property/source identity |
| Meaningful price changes | Alert threshold max(3,000 PLN, 0.5%); price history retained | Define property-level drop baseline; another source's PRICE_DROP can still alert |
| Material enrichment | Recommendation improved compares new true feature flags and opportunity delta | Enrichment-only unchanged-price observations are UNCHANGED and non-notifiable; add approved material-change event |
| Major score/tier improvement | Recommendations compare opportunity delta >=10 and crossing 80 | No durable delivery-time buyer ranking/confidence/market snapshot; approve buyer-based improvement contract |
| No unchanged repeats | UNCHANGED alerts suppressed; event-key outbox dedup and family cooldown | Top Picks allows cooldown resends (14 days by default) without material improvement; this conflicts with desired inbox |
| No duplicate-source repeats | Confirmed NEW suppression and representative reduction; same-source complete-link 24h family layer | Recommendation history is listing-based; representative changes can bypass history; confirmed PRICE_DROP isn't blanket suppressed |

Family groups are transient, strongest same-source POSSIBLE evidence, not persistent
property clusters; cross-source and confirmed-cluster pairs are excluded. Family
cooldown compares current effective assessments, not immutable delivery snapshots.
Sibling improvement exceptions use existing score/tier/confirmed features and price
rules. This launch preview intentionally does not apply possible-family suppression.
Daily Top Picks stays disabled; no post-launch business rule was modified here.

## Manual cleanup versus API deletion

Recommend manual cleanup by the user, after export if desired and only after all
launch gates. There are no persisted Telegram chat/message pairs with which to
reliably enumerate historical sends. IDs cannot be derived from listing IDs.
The official [deleteMessage API](https://core.telegram.org/bots/api#deletemessage)
normally restricts deletion to messages under 48 hours old; outgoing messages in
private chats/groups/supergroups are permitted, other scopes depend on permissions.
Certain service messages cannot be deleted and private dice has an extra age rule.
[deleteMessages](https://core.telegram.org/bots/api#deletemessages) accepts 1–100 IDs
with the same limitations; batching does not enable complete old-history cleanup.
Verified against official documentation on 2026-10-05. No deletion API was called.
Persist IDs for future delivery audit/recent controlled cleanup, not as a solution
for the untracked existing conversation.

## Rollback strategy

Before cleanup, retain a consistent verified DB/config/version backup and approved
preview/manifest. Visual cleanup is not reversible from SQLite; Telegram content
export is separate. Before any future send, aborting leaves preserved state intact.
During a partial launch, stop that launch through the approved operator process;
retain its ledger, successes and uncertainties. Do not clear history and retry all
20. Resume only unambiguously unsent intents for the same generation; manually
resolve uncertain sends before retry. Any restored DB must be reconciled against
Telegram messages already delivered, or the restore can cause duplicates. Avoid
restoring over newer buyer decisions; export/reconcile their changes first.

After Shared Buyer migration, never roll back to a writer that does not understand
the new personal tables. Use a compatible rollback version or an explicitly
approved backup restoration with decision reconciliation. Do not restore source
inventory to solve chat aesthetics.

## Exact future launch sequence (not executed)

There is deliberately no runnable launch command yet. The existing `top_picks
--send` is not an approved V2 launcher: it has the wrong age/history/duplicate gates
and no durable launch delivery ledger. These ordered steps are the runbook for a
later authorized implementation/operator task, with a halt at every failed gate.

1. Finish and review the final integration of correctness/performance/enrichment/
   calibration work; record exact commit, profile hash and benchmark configuration.
2. Implement and validate a dedicated generation-based launch ledger and sender,
   saved HTML/keyboard/chat/message identifiers, uncertain-send handling, explicit
   old-PENDING disposition and post-launch property baseline. Test crash/retry and
   representative-change cases on temporary databases. Obtain business-rule approval.
3. Obtain explicit user choices listed below; verify the intended Telegram context
   and buyer access. Keep Daily Top Picks disabled unless separately authorized.
4. In an authorized maintenance window, the operator quiesces writers/control and
   deliveries using the existing operational process; do not modify Scheduled Tasks
   implicitly. Capture consistent DB/config/version backup and restore-test it.
5. Complete correctness/enrichment gates in that controlled final state. Audit
   confirmed clusters and ambiguous tracked follow-ups; retain all source identities,
   price history, notes and decisions. If Shared Buyer is approved, run its explicit
   reviewed migration once and verify reports; otherwise retain legacy mode.
6. Run the read-only preview on the final verified snapshot with the exact final
   profile and aware reference time. Review all exclusions, warnings, possible
   overlaps, anomaly/parking evidence, URL reachability, HTML and intended keyboards.
7. Freeze and approve an immutable at-most-20 manifest containing generation,
   ordered source/DB/cluster identities, effective facts/ranking evidence, code/profile
   provenance, destination and body/button payloads. Hash it. Re-preview if inputs
   change before delivery. Fewer than 20 is valid; never fill with rejects.
8. Preserve/archive V1 machine history; apply only the specifically approved pending
   intent disposition and generation boundary. Baseline all current inventory so
   it cannot reappear as NEW just because the conversation was cleaned.
9. User manually exports/clears the approved Telegram history scope and confirms
   completion. Do not infer completion from DB or API success. This is the last
   irreversible visual step before the dedicated initial inbox delivery.
10. Future dedicated sender delivers exactly the manifest order once per generation
    intent, recording responses and timestamps. Pause on uncertain or failed sends;
    reconcile before resuming. Preserve buyer/follow-up state in all keyboards.
11. Verify delivered count <=20, unique confirmed properties, links, body/buttons
    and ledger consistency. Only after this verification resume authorized workers
    with the approved genuinely-new/material-change policy and V2 baseline.
12. Monitor first new/drop/enrichment opportunities for duplicate/flood behavior;
    retain rollback artifacts and halt deliveries if audit diverges. No automatic
    history reset or inventory re-import is a recovery action.

## Choices requiring explicit approval

- Final buyer criteria/scoring calibration and readiness/enrichment acceptance.
- Score-first launch representative rule, quality tie policy, stale facts and any
  unresolved parking/link exceptions; apartment/house quotas if desired (none assumed).
- Manual cleanup destination, scope, timing and optional Telegram export.
- Preserve/archive/reset policy and the precise disposition of old pending intents;
  no blanket notification/recommendation or buyer-history reset assumed.
- Shared Buyer activate/defer decision, original primary identity, authorized buyers,
  migration and how personal disagreement/rejection should influence the launch inbox.
- Any reopening of legacy rejection, booked/contacted/viewed workflow changes.
- Post-launch material-change thresholds, property baselines, cooldown resends and
  activation of future sender/workers. Publishing this preparation branch is not
  authorization to execute this runbook.

## Preparation validation

In this isolated worktree, using its own Python 3.14 virtual environment:

- Focused preview/recommendation run: 56 passed, including 20 preview cases.
- Final full `python -m pytest -q`: 1,039 passed (293.92 seconds).
- `python -m ruff check .`: passed.
- `python -m pip check`: no broken requirements.
- `git diff --check` and staged diff checks: passed.

No production SQLite file, Telegram API, production worker, Scheduled Task,
Shared Buyer activation or Daily Top Picks configuration was touched. These
checks validate the preparation code, not the external future-launch gates.
