# Shared buyer mode

Personal choices belong to stable Telegram user IDs. Contact, appointments, viewing
observations and property notes belong to the shared property workflow. Any authorized
buyer can act on that workflow. The active buyer list supports one, two, or more people.

## Audit and state classification

Previously `buyer_property_followups` held one `status` per listing or confirmed
property cluster. It combined `FAVORITE` (the Interested button), `REJECTED`, and
`NEEDS_INFO` with `NEW`, `CONTACTED`, `VIEWING_BOOKED`, and `VIEWED`. There was no user
identity. Global `REJECTED` hid a listing from the buyer shortlist and follow-up report;
global `FAVORITE` gave it priority. `favorite_at` and `rejected_at` stored first occurrence
timestamps, not complete decision history. Notes were append-only and viewing evaluations
were keyed to the same follow-up. `/viewing` and `/viewed` and all callbacks authorized
one `TELEGRAM_ALLOWED_USER_ID`. Outbound alerts and recommendations used one
`TELEGRAM_CHAT_ID`. Scoring shortlist flags and delivered recommendation history were
separate machine-owned state.

| State | Ownership after upgrade |
| --- | --- |
| Interested (`FAVORITE` callback) | Personal `INTERESTED` decision |
| Reject (`REJECTED` callback) | Personal `REJECTED` decision |
| Need info (`NEEDS_INFO` callback) | Personal `NEEDS_INFO` decision |
| No decision | Absence of this buyer's decision row |
| NEW / CONTACTED / VIEWING_BOOKED / VIEWED | Shared operational follow-up |
| Property notes / viewing evaluation | Shared, unchanged |
| Opportunity score / automatic shortlist / recommendations / outbox | Existing operational policy, unchanged |

## Storage and queries

`buyer_decisions` has a cascading foreign key to the stable
`buyer_property_followups.id`, a 64-bit `telegram_user_id`, constrained decision,
`created_at`, and `updated_at`. A unique `(followup_id, telegram_user_id)` prevents
duplicate choices. The `(telegram_user_id, decision, followup_id)` index supports
personal lists. Follow-up listing/cluster indexes resolve listing + buyer and all
decisions for a property without duplicating listing identity in decision rows.

Using the existing follow-up identity retains confirmed-cluster behavior even if a
different source listing becomes its representative. Possible duplicates remain
independent. Deleting a follow-up deletes its personal decisions; deleting its listing
cascades through the follow-up. SQLite connections now enforce foreign keys. Derived
clusters still do not cascade away buyer history. If a later cluster joins multiple
tracked follow-ups, decision reads/writes for that cluster stop for review; they do not
silently choose a buyer history to discard. No cluster reconciliation was added.

Only a buyer's own row changes on a personal action. Repeating the same choice preserves
its timestamps. Changing a choice does not require the legacy global `--force` reopen.
No personal rejection changes shared status, automatic scores, or another buyer's choice.

`BuyerDecisionService.get_many` batches identity resolution and decision reads. Queries
use indexed choice selection and SQL intersections before batched rendering where
possible; undecided queries include never-tracked inventory. Shared interest is derived
when **every configured active buyer** has `INTERESTED`. One buyer suffices in single-buyer
mode; two produce “Both interested”; larger groups produce “All buyers interested”.
Inactive buyers' decisions remain stored but do not count toward current consensus.

`interested`, `rejected`, and `undecided` are personal filters. `waiting` means I am
interested and at least one other active buyer has no choice; `to-decide` means I have
no choice and another buyer is interested. Need info is a recorded choice, not absence.
`conflict` means active buyers include both Interested and Reject. There is no veto.

These decision lists cover known inventory, independent of score, freshness and the
automated recommendation shortlist. Existing automated shortlist reports remain
available; migrated personal favorites are viewed with the decision report below.

## Configuration and Telegram presentation

Store configuration only in ignored local settings or environment variables:

```dotenv
TELEGRAM_ALLOWED_USER_IDS=<first-user-id>,<second-user-id>
TELEGRAM_PRIMARY_BUYER_ID=<original-buyer-id>
TELEGRAM_BUYER_LABELS={"<first-user-id>":"Buyer A","<second-user-id>":"Buyer B"}
```

Replace placeholders with actual positive numeric IDs locally. Display labels are
optional, unique, and limited to 24 characters without control characters. Default labels
are Buyer 1, Buyer 2, etc., in stable numeric-ID order; raw user IDs are not shown.
Labels are presentation only. The legacy `TELEGRAM_ALLOWED_USER_ID` still works as a
one-person allowed list and deterministic primary buyer. If both allowed variables
are present, the legacy ID must be included in the plural list. For a plural list with
one member, that member is the primary fallback; a larger list never guesses a primary.
An explicit primary must be allowed. Invalid settings fail closed without logging values.

The NEW property keyboard has three compact action rows below its state summary:
`❓ Need info | ☎️ Contacted`, `📅 Book viewing | 👀 Viewed`, and
`⭐ Interested | 🚫 Reject`. Household actions follow the existing valid transitions;
Viewed is available directly from NEW or CONTACTED because the workflow deliberately
supports recording actions after the fact. Personal buttons remain available at every
household stage. Callback strings stay compatible with previously delivered cards.
Repeating a household state or the same appointment preserves its timestamps and rows,
just as repeating a personal decision does. A different appointment still reschedules it.

Activation requires trusted explicit primary and partner Telegram user IDs. If the
partner is absent, code can be deployed with legacy configuration retained; do not run
the migration or invent an ID. Existing buyer tables already support activation.
Inspect legacy follow-ups as well as `buyer_decisions`: an empty decisions table does
not mean that legacy personal statuses or favorite/rejection timestamps are empty.

All message commands and callbacks authorize the acting Telegram `from.id` against
the allowed set. Callback strings retain the bounded `fu:<listing-id>:<action>` format;
they never carry the acting identity, which comes from Telegram. Personal buttons stay
available at any shared workflow stage. A refresh shows each active buyer's decision
and derived consensus alongside the shared workflow header. It edits only the keyboard,
preserving the existing listing message. Old keyboards still use compatible callbacks;
`STATUS` refreshes them and reports current decisions. Refresh or acknowledgement failure
does not roll back a committed choice. This feature uses the existing official Bot API.

Minimal inbound commands:

```text
/shortlist
/shared
/decisions <listing-id>
/viewing <listing-id> YYYY-MM-DD HH:MM
/viewed <listing-id>
```

Shortlist replies show up to 20 properties and direct larger lists to the local report.
Both buyers need access to the configured Telegram context, for example an existing
shared group with the bot. Authorization does not forward a private chat's messages to
the other buyer. Alerts continue to use the single configured destination; multi-chat
broadcasting was deliberately excluded. Selective alert policy, notification families,
outbox retry/suppression, recommendation cooldowns and translation remain unchanged.

## Deterministic compatibility and migration

Schema initialization adds the new tables using the existing `create_all` convention,
but never assigns legacy data to a user. Run the explicit `buyer_decisions migrate`
command before enabling shared controls or sending configured buyer keyboards. Explicit
Shared Buyer settings (plural allowed IDs, primary buyer, or labels) fail before polling
or delivery if the migration receipt is missing. With only the legacy
`TELEGRAM_ALLOWED_USER_ID` setting and no receipt, the worker and delivered keyboards
retain the original single-user follow-up behavior, including global personal statuses
and explicit forced reopening. They do not create personal decisions or migrate data.
After the explicit migration, that same legacy setting uses the migrated personal
decisions for its one buyer. Migration is never inferred from configuration alone.

The data migration is one atomic transaction with a `shared_buyer_migration` receipt:

1. Current `FAVORITE`, `REJECTED`, or `NEEDS_INFO` becomes the primary buyer's choice.
2. For a currently operational row, a sole favorite/reject timestamp preserves the
   one provable personal preference. If both stamps exist, migration stops for review:
   they record first occurrences and cannot order later forced reopenings, even when
   timestamps differ. Current personal status takes precedence over the stamps.
   Past unstamped Need info cannot be inferred and is not guessed.
3. A current personal status is replaced by the strongest recorded shared workflow:
   viewed timestamp or existing viewing evaluation → VIEWED; otherwise appointment →
   VIEWING_BOOKED; otherwise contact timestamp → CONTACTED; otherwise NEW.
   Current operational statuses remain unchanged. All timestamps, notes and evaluation
   rows are retained. Existing evaluation implies viewed operational evidence, preserving
   access to evaluations historically permitted under FAVORITE.
4. Legacy choices without a primary ID fail before any data changes. Existing choice
   rows without a receipt also stop for review rather than being overwritten.
5. Reruns are no-ops and cannot overwrite newer choices. A different primary ID cannot
   reassign migrated data. After migration, legacy global personal writes fail even with
   `--force`; use a buyer identity. Ordinary workflow writes continue to work.

Without migration, the old follow-up API and legacy-configured controls retain legacy
behavior; explicitly configured shared controls are gated. Do not roll back to an older
writer after migration:
it does not understand the new personal tables and could recreate global rejection.

## Local interfaces and later production setup

These are setup instructions for a later reviewed production deployment, **not actions
performed by this branch's development task**. No real user IDs belong in Git.

1. After branch review/merge, pause the control and delivery workers through the normal
   operator process and take an authorized database backup. Do not run old/new writers
   concurrently during migration.
2. Confirm the real original buyer identity and the active buyers' shared Telegram context.
   Configure allowed IDs, primary buyer and optional labels in production local settings.
3. On the intended production database, run the explicit migration once:

```powershell
.\.venv\Scripts\python.exe -m app.monitoring.buyer_decisions migrate
```

An explicit `--primary-buyer-id` is also accepted, but must belong to the configured
allowed set. `--database <path>` before the subcommand selects a deliberate local database.
Review migration errors and the assigned personal/shared reports before restarting workers.
Schema changes may exist after a failed migration, but legacy choices remain unmodified.

```powershell
.\.venv\Scripts\python.exe -m app.monitoring.buyer_decisions list --filter interested --user-id <buyer-id>
.\.venv\Scripts\python.exe -m app.monitoring.buyer_decisions list --filter shared
.\.venv\Scripts\python.exe -m app.monitoring.buyer_decisions list --filter waiting --user-id <buyer-id>
.\.venv\Scripts\python.exe -m app.monitoring.buyer_decisions list --filter to-decide --user-id <buyer-id>
.\.venv\Scripts\python.exe -m app.monitoring.buyer_decisions list --filter conflict
.\.venv\Scripts\python.exe -m app.monitoring.buyer_decisions show <listing-id>
.\.venv\Scripts\python.exe -m app.monitoring.buyer_decisions set <listing-id> INTERESTED --user-id <buyer-id>
.\.venv\Scripts\python.exe -m app.monitoring.followup reject <listing-id> "Reason" --user-id <buyer-id>
```

`list` and `show` use SQLite read-only mode. `set` updates only the selected active buyer.
Existing `followup set-status ... FAVORITE|REJECTED|NEEDS_INFO --user-id ...` is supported.
Reject reasons remain shared append-only property notes, matching prior note semantics.
`followup` without buyer identity cannot recreate global personal statuses after migration.

Deployment may first retain only the legacy single-user configuration, without running
the personal-decision migration. Before later enabling Shared Buyer mode, the operator
must confirm the primary buyer, authorized IDs and shared chat access; any ambiguous
legacy timestamps or joined tracked clusters need manual review. Private-chat
broadcasting and private viewing impressions are future product choices, not
prerequisites for this shared-context mode.
