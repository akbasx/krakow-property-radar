"""Read-only audit of persisted listing links and local recovery evidence."""

import argparse
import sys
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.database import ListingRepository, create_database_engine
from app.database.models import ListingRecord
from app.telegram.presentation import resolve_listing_url

_DATABASE_PATH = Path("data/property_radar.db")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", default="otodom")
    parser.add_argument("--limit", type=int, default=50)
    args = parser.parse_args(argv)
    if args.limit <= 0:
        parser.error("--limit must be positive.")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    path = _DATABASE_PATH.resolve()
    if not path.is_file():
        parser.error(f"Database not found: {path}")
    engine = create_database_engine(f"sqlite:///file:{path.as_posix()}?mode=ro&uri=true")
    try:
        repository = ListingRepository(sessionmaker(engine, expire_on_commit=False))
        with repository.session_factory() as session:
            rows = session.scalars(
                select(ListingRecord)
                .where(ListingRecord.source == args.source)
                .order_by(ListingRecord.last_seen_at.desc(), ListingRecord.id.desc())
            ).all()

        outcomes = [
            (row, _legacy_available(row.url), resolve_listing_url(row.url))
            for row in rows
        ]
        before_available = sum(before for _, before, _ in outcomes)
        after_available = sum(
            resolution.canonical_url is not None for _, _, resolution in outcomes
        )
        recovered = sum(
            not before and resolution.canonical_url is not None
            for _, before, resolution in outcomes
        )
        still_unavailable = [
            row for row, _, resolution in outcomes if resolution.canonical_url is None
        ]
        print(f"Source: {args.source}")
        print(f"Persisted candidates inspected: {len(outcomes)}")
        print(f"Usable before: {before_available}")
        print(f"Usable after: {after_available}")
        print(f"Newly recoverable from stored URL evidence: {recovered}")
        print(f"Still unavailable: {len(still_unavailable)}")
        print(
            "DB | SOURCE ID | URL TYPE | BEFORE | AFTER | METHOD | "
            "STORED URL (REDACTED) | TITLE / REASON"
        )
        for row, before, resolution in _select_samples(outcomes, args.limit):
            title_or_reason = (
                row.title[:72]
                if resolution.canonical_url is not None
                else (resolution.reason or "unavailable")
            )
            print(
                f"{row.id} | {row.source_listing_id} | {_url_type(row.url)} | "
                f"{'YES' if before else 'NO'} | "
                f"{'YES' if resolution.canonical_url else 'NO'} | "
                f"{resolution.method} | {_redacted_url(row.url)} | {title_or_reason}"
            )
            if resolution.canonical_url is not None:
                print(f"   Safe final URL: {resolution.canonical_url}")
        return 0
    finally:
        engine.dispose()


def _select_samples(outcomes, limit: int):
    unavailable = [item for item in outcomes if item[2].canonical_url is None]
    recovered = [
        item
        for item in outcomes
        if not item[1] and item[2].canonical_url is not None
    ]
    usable = [
        item
        for item in outcomes
        if item[1] and item[2].canonical_url is not None
    ]
    if limit == 1:
        return (recovered or unavailable or usable)[:1]
    recovery_slots = min(len(recovered), max(0, limit // 4))
    remaining = limit - recovery_slots
    unavailable_slots = min(len(unavailable), (remaining + 1) // 2)
    usable_slots = limit - recovery_slots - unavailable_slots
    if usable_slots > len(usable):
        unavailable_slots = min(
            len(unavailable), unavailable_slots + usable_slots - len(usable)
        )
    return (
        recovered[:recovery_slots]
        + unavailable[:unavailable_slots]
        + usable[:usable_slots]
    )


def _url_type(url: str) -> str:
    parts = urlsplit(url)
    host = (parts.hostname or "").casefold()
    if host in {"www.otodom.pl", "otodom.pl"}:
        return "OTODOM_OFFER"
    if host == "clicks.alerts.otodom.pl":
        query = parse_qs(parts.query)
        if any(key.casefold() in {"url", "target", "redirect"} for key in query):
            return "OTODOM_TRACKER_WITH_TARGET"
        return "OTODOM_OPAQUE_TRACKER"
    return "OTHER_URL"


def _redacted_url(url: str) -> str:
    parts = urlsplit(url)
    host = parts.hostname or "unknown-host"
    if host == "clicks.alerts.otodom.pl":
        pieces = [piece for piece in parts.path.split("/") if piece]
        visible_path = "/".join(pieces[:2])
        opaque = "/<opaque-path>" if len(pieces) > 2 else ""
        query = f"?keys={','.join(sorted(parse_qs(parts.query)))}" if parts.query else ""
        return f"{parts.scheme}://{host}/{visible_path}{opaque}{query}"
    query = "?<redacted>" if parts.query else ""
    fragment = "#<redacted>" if parts.fragment else ""
    return f"{parts.scheme}://{parts.netloc}{parts.path}{query}{fragment}"


def _legacy_available(url: str, depth: int = 0) -> bool:
    """Reproduce the prior display-eligibility rule for before/after counts."""

    if depth > 4:
        return False
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").casefold()
    except ValueError:
        return False
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        return False
    if host in {"otodom.pl", "www.otodom.pl"} and "/oferta/" in parts.path:
        return True
    if host == "clicks.alerts.otodom.pl":
        query = parse_qs(parts.query)
        return any(
            _legacy_available(unquote(target), depth + 1)
            for target in query.get("url", []) + query.get("target", [])
        )
    return len(url) <= 512


if __name__ == "__main__":
    raise SystemExit(main())
