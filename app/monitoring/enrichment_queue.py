"""Read-only queue of buyer candidates whose important facts need manual verification.

Access/compliance: opens only the local SQLite database in read-only mode. It
never requests portal URLs, opens a browser, writes listing data, or delivers
notifications.
"""

import argparse
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.config_loader import load_search_profile
from app.database import ListingRepository, create_database_engine
from app.database.models import ListingRecord, ManualListingEnrichment, PropertyClusterMember
from app.recommendations.followup import BuyerFollowupService, FollowupStatus, _resolve_target
from app.recommendations.service import RecommendationService, RecommendationSettings
from app.scoring import RecommendationClass

_DATABASE_PATH = Path("data/property_radar.db")
_INCLUDED_CLASSES = (
    RecommendationClass.STRONG_CANDIDATE,
    RecommendationClass.WORTH_REVIEWING,
)
_STATUS_PRIORITY = {
    FollowupStatus.NEW: 0,
    FollowupStatus.NEEDS_INFO: 1,
    FollowupStatus.CONTACTED: 2,
    FollowupStatus.VIEWING_BOOKED: 3,
    FollowupStatus.FAVORITE: 4,
    FollowupStatus.VIEWED: 5,
}


@dataclass(frozen=True, slots=True)
class EnrichmentEntry:
    candidate: object
    followup: object
    missing: tuple[str, ...]
    display_url: str | None


def critical_missing(listing, manual=None) -> tuple[str, ...]:
    """Return only facts not explicitly present in the persisted listing."""

    missing = []
    if listing.has_parking is None:
        missing.append("parking")
    if not listing.street:
        missing.append("exact address")
    if listing.construction_year is None:
        missing.append("construction year")
    if listing.condition is None:
        missing.append("condition / renovation requirement")
    text = " ".join(
        value or "" for value in (listing.title, listing.description, listing.url)
    ).casefold()
    garden_relevant = listing.has_garden is True or "ogród" in text or "ogrod" in text
    garden_relevant = garden_relevant or (manual is not None and manual.garden is True)
    if listing.property_type.value == "apartment":
        if listing.floor is None:
            missing.append("floor")
        # Elevator is currently a manual-only fact. Both explicit values resolve
        # the apartment checklist; only an absent manual value remains unknown.
        elevator = None if manual is None else manual.elevator
        if elevator is None:
            missing.append("elevator")
        if listing.has_balcony is None and listing.has_terrace is None:
            missing.append("balcony / terrace")
    garden = listing.has_garden if manual is None or manual.garden is None else manual.garden
    legal_status = None if manual is None else manual.garden_legal_status
    if garden_relevant and garden is not False and legal_status in {None, "unknown"}:
        missing.append("garden legal status")
    if not listing.url:
        missing.append("source URL")
    return tuple(missing)


def build_queue(repository, *, limit: int = 15) -> list[EnrichmentEntry]:
    """Reuse buyer ranking while retaining separate POSSIBLE-duplicate records."""

    service = RecommendationService(
        repository,
        load_search_profile("config/search_profile.yaml"),
        RecommendationSettings.from_environment(),
    )
    candidates = service.buyer_ranking_candidates(
        limit=10_000, preserve_possible_duplicates=True
    )
    followups = BuyerFollowupService(repository.session_factory)
    entries = []
    for candidate in candidates:
        assessment = candidate.buyer_assessment
        if assessment is None or assessment.recommendation_class not in _INCLUDED_CLASSES:
            continue
        state = followups.get(candidate.database_id)
        if state.status is FollowupStatus.REJECTED:
            continue
        manual = _manual_for_candidate(repository, candidate)
        missing = critical_missing(candidate.listing, manual)
        if not missing:
            continue
        display_url = select_display_url(_persisted_urls(repository, candidate))
        entries.append(EnrichmentEntry(candidate, state, missing, display_url))
    entries.sort(key=_queue_key)
    return entries[:limit]


def _manual_for_candidate(repository, candidate):
    with repository.session_factory() as session:
        record = session.get(ListingRecord, candidate.database_id)
        if record is None:
            return None
        target = _resolve_target(session, record.id)
        return session.scalar(
            select(ManualListingEnrichment).where(
                ManualListingEnrichment.listing_id == target.listing_id
            )
        )


def _persisted_urls(repository, candidate) -> list[tuple[str, str]]:
    """Read candidate and confirmed-cluster URLs only; never resolve them."""

    with repository.session_factory() as session:
        record = session.get(ListingRecord, candidate.database_id)
        if record is None:
            return []
        urls = [(record.source, record.url)]
        cluster_id = session.scalar(
            select(PropertyClusterMember.cluster_id).where(
                PropertyClusterMember.listing_id == record.id
            )
        )
        if cluster_id is None:
            return urls
        members = session.scalars(
            select(ListingRecord)
            .join(PropertyClusterMember)
            .where(PropertyClusterMember.cluster_id == cluster_id)
        )
        return [(member.source, member.url) for member in members]


def select_display_url(persisted_urls: list[tuple[str, str]]) -> str | None:
    """Choose the best complete local URL without synthesising or following it."""

    valid = [
        (index, source, url)
        for index, (source, url) in enumerate(persisted_urls)
        if _displayable_url(source, url)
    ]
    if not valid:
        return None
    _, _, url = min(valid, key=lambda item: (_url_priority(item[1], item[2]), item[0]))
    return url


def _displayable_url(source: str, url: str) -> bool:
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        return False
    host = parts.hostname or ""
    if source == "nieruchomosci_online" and host.endswith("nieruchomosci-online.pl"):
        return bool(re.search(r"/[^/]+/\d+\.html$", parts.path))
    return not _is_tracking_url(url)


def _is_tracking_url(url: str) -> bool:
    return (urlsplit(url).hostname or "").casefold() == "clicks.alerts.otodom.pl"


def _url_priority(source: str, url: str) -> int:
    host = (urlsplit(url).hostname or "").casefold()
    if source == "otodom" and host in {"otodom.pl", "www.otodom.pl"} and "/oferta/" in url:
        return 0
    return 1


def _queue_key(entry: EnrichmentEntry):
    assessment = entry.candidate.buyer_assessment
    assert assessment is not None
    # Existing ranking remains primary. Follow-up and checklist usefulness only
    # refine otherwise comparable buyer candidates.
    return (
        _INCLUDED_CLASSES.index(assessment.recommendation_class),
        -assessment.ranking_score,
        -assessment.personal_score,
        _STATUS_PRIORITY.get(entry.followup.status, 99),
        "parking" not in entry.missing,
        len(entry.missing),
        entry.candidate.database_id,
    )


def format_queue(entries: list[EnrichmentEntry]) -> str:
    lines = ["=== ENRICHMENT QUEUE ==="]
    if not entries:
        return "\n".join(lines + ["No current buyer candidates need manual fact-checking."])
    for rank, entry in enumerate(entries, 1):
        candidate = entry.candidate
        listing = candidate.listing
        assessment = candidate.buyer_assessment
        assert assessment is not None
        location = ", ".join(item for item in (listing.district, listing.city) if item)
        parking = "unknown" if listing.has_parking is None else (
            "confirmed" if listing.has_parking else "not confirmed"
        )
        lines.extend((
            "",
            f"{rank}. DB {candidate.database_id} | "
            f"{assessment.recommendation_class.value} | "
            f"Score: {assessment.ranking_score} | {location}",
            f"   {listing.price_pln:,} PLN | {listing.area_m2:g} m² | {listing.rooms} rooms",
            f"   Parking: {parking}",
            f"   Missing: {', '.join(entry.missing)}",
            f"   Source: {listing.source or 'unknown'}",
            f"   URL: {entry.display_url or 'unavailable'}",
            f"   Follow-up: {entry.followup.status.value}",
            f"   Duplicate: {_duplicate_context(candidate)}",
            f"   Why now: {_why_now(entry)}",
        ))
    return "\n".join(lines)


def format_listing(entry: EnrichmentEntry) -> str:
    listing = entry.candidate.listing
    known = ("price", "area", "rooms", "location")
    parking = (
        "confirmed"
        if listing.has_parking
        else "unknown" if listing.has_parking is None else "not confirmed"
    )
    lines = [
        f"=== ENRICHMENT CHECKLIST: DB {entry.candidate.database_id} ===",
        f"Known: {', '.join(known)}",
        f"Parking: {parking}",
        f"Source: {listing.source or 'unknown'}",
        "Needs verification:",
        *(f"[ ] {item}" for item in entry.missing),
        f"Source URL: {entry.display_url or 'unavailable'}",
        f"Duplicate: {_duplicate_context(entry.candidate)}",
    ]
    return "\n".join(lines)


def _duplicate_context(candidate) -> str:
    if candidate.confirmed_cluster_size > 1:
        return f"confirmed cluster representative ({candidate.confirmed_cluster_size} sources)"
    if candidate.possible_duplicate_ids:
        return "POSSIBLE overlap with DB " + ", ".join(map(str, candidate.possible_duplicate_ids))
    return "none"


def _why_now(entry: EnrichmentEntry) -> str:
    assessment = entry.candidate.buyer_assessment
    assert assessment is not None
    prefix = (
        "strong candidate"
        if assessment.recommendation_class is RecommendationClass.STRONG_CANDIDATE
        else "worth reviewing"
    )
    return f"{prefix} with {len(entry.missing)} unresolved critical fact(s)"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--limit", type=int, default=15)
    group.add_argument("--listing-id", type=int)
    args = parser.parse_args(argv)
    if args.limit <= 0:
        parser.error("--limit must be positive")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    path = _DATABASE_PATH.resolve()
    if not path.is_file():
        print("No known inventory. Run an authorized import or monitoring first.")
        return 0
    engine = create_database_engine(f"sqlite:///file:{path.as_posix()}?mode=ro&uri=true")
    try:
        repository = ListingRepository(sessionmaker(engine, expire_on_commit=False))
        entries = build_queue(repository, limit=10_000)
        if args.listing_id is not None:
            entry = next(
                (item for item in entries if item.candidate.database_id == args.listing_id),
                None,
            )
            if entry is None:
                print(
                    f"No eligible enrichment candidate for DB ID: {args.listing_id}",
                    file=sys.stderr,
                )
                return 2
            print(format_listing(entry))
        else:
            print(format_queue(entries[:args.limit]))
        return 0
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
