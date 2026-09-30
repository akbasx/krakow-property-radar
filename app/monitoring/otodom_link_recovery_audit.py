"""Read-only audit of Otodom Gmail alert evidence for unavailable listing links."""

import argparse
import re
import sys
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from html import unescape
from pathlib import Path
from urllib.parse import unquote, urlsplit

from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.database import create_database_engine
from app.database.models import ListingRecord
from app.gmail import (
    GmailAuthenticationError,
    GmailClient,
    GmailMessageNotFoundError,
    authenticate_gmail,
    normalize_gmail_message,
)
from app.gmail.parsers import OtodomEmailParser
from app.gmail.service import build_gmail_service
from app.telegram.presentation import resolve_listing_url

_DATABASE_PATH = Path("data/property_radar.db")
_MAX_MESSAGES = 5000
_URL_PATTERN = re.compile(r"https?://[^\s\"'<>]+", re.IGNORECASE)
_SOURCE = "otodom"


@dataclass(frozen=True, slots=True)
class ListingEvidence:
    id: int
    source_listing_id: str
    url: str
    title: str
    first_seen_at: datetime
    last_seen_at: datetime


@dataclass(frozen=True, slots=True)
class AuditResult:
    listing: ListingEvidence
    status: str
    message_found: bool
    method: str
    canonical_url: str | None = None


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=150)
    args = parser.parse_args(argv)
    if args.limit <= 0:
        parser.error("--limit must be positive.")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    path = _DATABASE_PATH.resolve()
    if not path.is_file():
        parser.error(f"Database not found: {path}")
    engine = create_database_engine(read_only_database_url(path))
    try:
        with sessionmaker(engine)() as session:
            unavailable = [
                ListingEvidence(
                    row.id, row.source_listing_id, row.url, row.title,
                    row.first_seen_at, row.last_seen_at,
                )
                for row in session.scalars(
                    select(ListingRecord)
                    .where(ListingRecord.source == _SOURCE)
                    .order_by(ListingRecord.last_seen_at.desc(), ListingRecord.id.desc())
                )
                if _stored_link_unavailable(row.url)
            ][: args.limit]

        # Uses the project's Gmail readonly scope and existing normalized parser.
        try:
            client = GmailClient(build_gmail_service(authenticate_gmail()))
        except GmailAuthenticationError as error:
            print(f"Audit unavailable: {error}", file=sys.stderr)
            return 2
        results, messages_read = audit_records(unavailable, client)
        _report(results, messages_read, len(unavailable))
        return 0
    finally:
        engine.dispose()


def audit_records(records: list[ListingEvidence], client, *, max_messages: int = _MAX_MESSAGES):
    """Search for each persisted title in its own observation window; never mutate Gmail."""

    if not records:
        return [], 0
    parser = OtodomEmailParser()
    results: list[AuditResult] = []
    fetched_ids: set[str] = set()
    fetched_messages: dict[str, object] = {}
    messages_read = 0
    for record in records:
        if messages_read >= max_messages:
            results.append(AuditResult(record, "MESSAGE_NOT_FOUND", False, "message_limit_reached"))
            continue
        title = record.title.replace('"', " ").strip()
        start = _as_utc(record.first_seen_at).date()
        end = _as_utc(record.last_seen_at).date() + timedelta(days=1)
        query_term = (
            record.source_listing_id
            if re.fullmatch(r"ID[A-Za-z0-9]+", record.source_listing_id)
            else f'"{title}"'
        )
        query = (
            "in:anywhere from:zapisane-wyszukiwania@alerts.otodom.pl "
            f"after:{start:%Y/%m/%d} before:{end:%Y/%m/%d} {query_term}"
        )
        try:
            message_ids = client.search_message_ids(query, max_results=20)
        except Exception:
            raise RuntimeError("Gmail historical search failed; audit is incomplete.") from None
        if not message_ids:
            results.append(AuditResult(record, "MESSAGE_NOT_FOUND", False, "no_title_match"))
            continue
        emails = []
        for message_id in message_ids:
            if messages_read >= max_messages:
                break
            try:
                if message_id not in fetched_messages:
                    fetched_messages[message_id] = client.fetch_message(message_id)
            except GmailMessageNotFoundError:
                continue
            email = normalize_gmail_message(fetched_messages[message_id])
            if message_id not in fetched_ids:
                fetched_ids.add(message_id)
                messages_read += 1
            if parser.can_parse(email):
                parsed_listings = parser.parse(email)
                exact_offer_match = any(
                    _offer_identity(url) == record.source_listing_id
                    for url in _canonical_urls_from_email(
                        email.html_body or "", email.text_body or ""
                    )
                )
                if exact_offer_match or any(
                    item.source_listing_id == record.source_listing_id
                    for item in parsed_listings
                ):
                    urls = _canonical_urls_from_email(email.html_body or "", email.text_body or "")
                    emails.append((message_id, urls))
        if not emails:
            results.append(
                AuditResult(record, "AMBIGUOUS", False, "title_match_identity_unmatched")
            )
            continue
        candidates: set[str] = set()
        for _message_id, urls in emails:
            # Exact source identity in an offer URL wins over card-level association.
            exact = [url for url in urls if _offer_identity(url) == record.source_listing_id]
            if exact:
                candidates.update(exact)
            elif len(urls) == 1:
                candidates.update(urls)
        if len(candidates) == 1:
            results.append(
                AuditResult(
                    record,
                    "RECOVERABLE",
                    True,
                    "exact_id_or_single_offer",
                    next(iter(candidates)),
                )
            )
        elif len(candidates) > 1 or any(len(urls) > 1 for _, urls in emails):
            results.append(AuditResult(record, "AMBIGUOUS", True, "multiple_offer_candidates"))
        else:
            results.append(AuditResult(record, "NO_CANONICAL_EVIDENCE", True, "no_canonical_offer"))
    return results, messages_read


def _canonical_urls_from_email(*bodies: str) -> list[str]:
    urls: set[str] = set()
    for body in bodies:
        source = unescape(body)
        for _ in range(4):
            # Do not mistake URL-looking text inside an unsafe URI scheme for an href.
            safe_source = re.sub(
                r"(?:javascript|data|file):[^\s\"'<>]+", " ", source, flags=re.IGNORECASE
            )
            candidates = [
                match.group(0).rstrip(".,);]}")
                for match in _URL_PATTERN.finditer(safe_source)
            ]
            for candidate in candidates:
                resolution = resolve_listing_url(candidate)
                if _is_canonical_offer(resolution.canonical_url):
                    urls.add(resolution.canonical_url)
            decoded = unquote(source)
            if decoded == source:
                break
            source = decoded
    return sorted(urls)


def _is_canonical_offer(url: str | None) -> bool:
    if not url:
        return False
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return (
        parts.hostname == "www.otodom.pl"
        and parts.path.startswith("/pl/oferta/")
        and "-ID" in parts.path
    )


def _offer_identity(url: str) -> str:
    match = re.search(r"-((?:ID)[A-Za-z0-9]+)(?:\.html)?$", urlsplit(url).path)
    return match.group(1) if match else ""


def _stored_link_unavailable(url: str) -> bool:
    from app.telegram.presentation import resolve_listing_url

    return resolve_listing_url(url).canonical_url is None


def read_only_database_url(path: Path) -> str:
    """Construct SQLite URI mode=ro for the audit's production DB connection."""

    return f"sqlite:///file:{path.resolve().as_posix()}?mode=ro&uri=true"


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _report(results: list[AuditResult], messages_read: int, total_selected: int) -> None:
    from collections import Counter

    counts = Counter(result.status for result in results)
    print(f"Unavailable records selected: {total_selected}")
    print(f"Original Gmail messages retrieved: {messages_read}")
    print("Persisted listing-to-Gmail ID linkage: none (backfill receipts are unlinked)")
    for status in ("RECOVERABLE", "AMBIGUOUS", "MESSAGE_NOT_FOUND", "NO_CANONICAL_EVIDENCE"):
        print(f"{status}: {counts[status]}")
    print("DB | SOURCE ID | IDENTITY | MESSAGE | STATUS | METHOD | CANONICAL URL")
    for result in results:
        print(
            f"{result.listing.id} | {result.listing.source_listing_id} | "
            f"NO | {'YES' if result.message_found else 'NO'} | "
            f"{result.status} | {result.method} | {result.canonical_url or '-'}"
        )


if __name__ == "__main__":
    raise SystemExit(main())
