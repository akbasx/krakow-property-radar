# krakow-property-radar

A local Python project for monitoring property listings from Polish real-estate portals, normalizing and filtering listings, scoring opportunities, tracking price history, deduplicating results, and delivering alerts.

## Current status

The project currently provides its shared validated data models and YAML search profile. Scraping, portal adapters, business logic, persistence, scheduling, and Telegram integration have not been implemented.

## Planned architecture

- `app/sources/`: independent adapters for property portals and official feeds
- `app/ingestion/`: compliant normalized input providers and ingestion orchestration
- `app/events/`: identity-safe listing change detection
- `app/database/`: SQLAlchemy persistence and price history
- `app/monitoring/`: ingestion, filtering, and persistence orchestration
- `app/normalize/`: conversion of source-specific data into a shared internal model
- `app/filters/`: configurable listing filters
- `app/scoring/`: opportunity scoring
- `app/deduplication/`: cross-source duplicate detection
- `app/database/`: SQLite persistence and price history
- `app/scheduler/`: recurring monitoring jobs
- `app/telegram/`: Telegram notifications
- `app/gmail/`: read-only Gmail OAuth, normalization, and email ingestion
- `config/`: non-secret project configuration
- `tests/`: automated tests

## Shared models and search criteria

`PropertyListing` is the portal-independent representation that future source adapters will produce. It validates normalized property, location, feature, seller, and timestamp data, and derives the PLN price per square metre from price and area.

The active `SearchProfile` is loaded and validated from `config/search_profile.yaml`. Change search criteria in that YAML file rather than hardcoding them in Python. The structure is designed so additional profile files can be introduced later; only one active profile is included now. Construction year and garden settings are preferences, while the required criteria remain explicit in the profile.

### Active search criteria

- Sale listings in Kraków or the surrounding 15 km search area
- Maximum price of 900,000 PLN and minimum area of 60 m²
- No room-count restriction
- Apartments and houses from the primary or secondary market
- Parking required
- Kraków, south/south-west areas, construction from around 2015, and gardens preferred

Kraków remains the preferred location. Outside-city listings are allowed into `REVIEW`, but the exact 15 km radius is not yet enforced because geospatial verification has not been implemented. A future scoring layer must require a meaningful value advantage before such listings are surfaced for notification; no arbitrary advantage threshold is currently assumed.

## Source and filtering pipeline

Every portal will implement `SourceAdapter` and must return normalized `PropertyListing` objects. This boundary keeps portal-specific response formats out of filtering and other application components. `MockSourceAdapter` supplies deterministic local examples while no real portal integration exists.

`HardFilterEngine` compares normalized listings with the active profile and returns a structured `MATCH`, `REJECT`, or `REVIEW` result with human-readable reasons. A listing with explicitly unavailable required parking is rejected; unknown parking produces `REVIEW` unless another hard rule rejects the listing. An allowed outside-city listing also produces `REVIEW` until its distance can be verified. The minimum price, room count, preferred areas, construction year, and garden are not hard rejection rules in the active profile.

The planned processing flow is:

```text
Ingestion provider
    -> normalized PropertyListing
    -> HardFilterEngine
    -> SQLite persistence
    -> event detection (NEW / PRICE_DROP / PRICE_INCREASE / UNCHANGED)
    -> Telegram notification policy
```

Ingestion providers expose normalized listings only. The fixture provider supports deterministic local development without networking. Event detection currently compares only `(source, source_listing_id)` and deliberately does not perform cross-portal deduplication. Source access rules are documented in `docs/source_policy.md`.

## Local persistence

The default local database is `data/property_radar.db`; SQLite database, journal, and WAL files are ignored by Git. Database creation is explicit: create an engine with `create_database_engine()`, call `initialize_database(engine)`, then construct a SQLAlchemy `sessionmaker` and `ListingRepository`.

Each stored listing keeps its original `first_seen_at` and updates `last_seen_at` on every accepted observation. The latest normalized fields are retained. A `price_history` row is added only when the integer PLN price changes; unchanged observations do not duplicate history. The monitoring service persists `MATCH` and `REVIEW` listings while reporting rejected listings as skipped.

## Telegram notifications

Telegram notifications are outbound-only. `NEW` and `PRICE_DROP` events may notify when their filter decision is `MATCH` or `REVIEW`. Rejected listings, unchanged prices, price increases, and missing events remain silent.

Preview both supported alert formats locally with no credentials and no network calls:

```powershell
.\.venv\Scripts\python.exe -m app.telegram.preview
```

Preview currently persisted listings with current filter reasons, still without sending:

```powershell
.\.venv\Scripts\python.exe -m app.telegram.preview --persisted
```

Future live delivery requires `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`. Store them in local environment variables or `.env`; never commit `.env`. Live connectivity is an explicit manual action through `python -m app.telegram.test_connection` and never runs automatically.

## Gmail alert ingestion

The email foundation uses the official Gmail API with an OAuth Desktop App and exactly the `gmail.readonly` scope. OAuth client credentials belong at `secrets/gmail_credentials.json`; the reusable user token is stored at `secrets/gmail_token.json`. The entire `secrets/` directory and fallback root-level Gmail credential/token filenames are ignored by Git.

The email processing boundary is:

```text
Gmail API
    -> NormalizedEmail
    -> independent portal email parser
    -> PropertyListing
    -> hard filtering / persistence / Telegram
```

No portal-specific email parser is implemented yet. Gmail access never marks messages as read, changes labels, archives, deletes, or sends mail.

Run the explicit connection check or a limited metadata-only search with:

```powershell
.\.venv\Scripts\python.exe -m app.gmail.test_connection
.\.venv\Scripts\python.exe -m app.gmail.preview --query "newer_than:7d" --max-results 5
```

Both commands may start OAuth and access Gmail, so they run only when invoked manually. The preview prints sender, subject, date, and message ID—not message bodies or tokens.

For developer debugging of one known message, inspect its complete normalized metadata and bodies with:

```powershell
.\.venv\Scripts\python.exe -m app.gmail.inspect_message --message-id 1a0af088e0bb11e5
```

This is a read-only diagnostic utility for studying email structure, not the production ingestion path. It prints full plain-text and raw HTML bodies locally but does not execute HTML, fetch remote resources, follow links, download attachments, or modify Gmail state.

Otodom saved-search alerts can be parsed from already-received Gmail content without visiting Otodom pages or resolving tracking links. Preview only the resulting normalized listings with:

```powershell
.\.venv\Scripts\python.exe -m app.gmail.preview_parse --message-id <MESSAGE_ID>
```

The parser supports apartment and house sale-alert subjects and leaves unavailable features unknown. Until a canonical listing ID is available safely, identity uses a SHA-256 fallback derived from property type, title, raw email location, area, and rooms; price, Gmail identity, and tracking URL are deliberately excluded.

## Gmail monitoring runner

Run the complete Gmail-to-filter pipeline without database writes or Telegram delivery first:

```powershell
.\.venv\Scripts\python.exe -m app.monitoring.gmail_runner --dry-run
```

Override the read-only Gmail search query when needed:

```powershell
.\.venv\Scripts\python.exe -m app.monitoring.gmail_runner --dry-run --query "in:anywhere newer_than:1d from:(zapisane-wyszukiwania@alerts.otodom.pl)"
```

An explicit production run is:

```powershell
.\.venv\Scripts\python.exe -m app.monitoring.gmail_runner
```

Production mode may write accepted observations to SQLite and send Telegram messages according to the existing notification policy. Gmail remains read-only in both modes. Repeated messages are made safe by stable listing identity plus persisted event detection, not by modifying Gmail.

## Local development setup

Python 3.14 or newer is required.

```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

Copy `.env.example` to `.env` only when local secrets are needed. Store all secrets in `.env` and never commit that file.

Run the checks with:

```powershell
.\.venv\Scripts\python.exe -m ruff check .
.\.venv\Scripts\python.exe -m pytest
```
