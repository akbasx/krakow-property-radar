"""Authorized historical Gmail inventory import; no notification dependencies."""

import argparse
from collections import Counter
from datetime import UTC, datetime

from sqlalchemy.orm import sessionmaker

from app.config_loader import load_search_profile
from app.database import create_database_engine, initialize_database
from app.database.conversion import ensure_utc, listing_to_record, update_record_from_listing
from app.database.models import BackfillReceipt, PriceHistoryRecord
from app.database.repository import MONITORED_ORIGIN, ListingRepository
from app.filters import FilterDecision, HardFilterEngine
from app.gmail import GmailClient, authenticate_gmail
from app.gmail.normalizer import normalize_gmail_message
from app.gmail.parsers import default_email_parsers
from app.gmail.service import build_gmail_service
from app.recommendations.lock import delivery_lock
from app.scoring import OpportunityScorer

DEFAULT_QUERY = (
    "in:anywhere {from:zapisane-wyszukiwania@alerts.otodom.pl "
    "from:powiadomienia@gratka.pl from:powiadomienia@morizon.pl "
    "from:support@nieruchomosci-online.pl}"
)


def backfill(client, repository, filter_engine, *, query=DEFAULT_QUERY, parsers=None):
    """Sort email evidence chronologically and atomically import each message once."""

    parsers = default_email_parsers() if parsers is None else parsers
    counts = Counter()
    emails = []
    for identity in client.iter_message_ids(query):
        counts["messages_scanned"] += 1
        try:
            email = normalize_gmail_message(client.fetch_message(identity))
            if email.sent_at is None or email.sent_at > datetime.now(UTC):
                counts["invalid_date"] += 1
                continue
            emails.append(email)
        except Exception:
            counts["errors"] += 1
    scorer = OpportunityScorer(filter_engine.profile)
    for email in sorted(emails, key=lambda item: (item.sent_at, item.message_id)):
        try:
            parser = next((p for p in parsers if p.can_parse(email)), None)
            if parser is None:
                counts["ignored"] += 1
                continue
            listings = parser.parse(email)
            counts["parsed"] += len(listings)
            with repository.session_factory.begin() as session:
                if session.get(BackfillReceipt, email.message_id) is not None:
                    counts["already_imported"] += 1
                    continue
                for listing in listings:
                    filtered = filter_engine.evaluate(listing)
                    counts[filtered.decision.value] += 1
                    if filtered.decision is FilterDecision.REJECT:
                        continue
                    opportunity = scorer.score(listing, filtered)
                    record = repository._find_record(
                        session, listing.source, listing.source_listing_id
                    )
                    if record is None:
                        record = listing_to_record(
                            listing, first_seen_at=email.sent_at, last_seen_at=email.sent_at
                        )
                        record.inventory_origin = MONITORED_ORIGIN
                        session.add(record)
                    else:
                        record.inventory_origin = MONITORED_ORIGIN
                        record.first_seen_at = min(
                            ensure_utc(record.first_seen_at), email.sent_at
                        )
                        if email.sent_at <= ensure_utc(record.last_seen_at):
                            counts["older_observations_skipped"] += 1
                            continue
                        if record.price_pln != listing.price_pln:
                            session.add(PriceHistoryRecord(
                                listing=record, previous_price_pln=record.price_pln,
                                new_price_pln=listing.price_pln, changed_at=email.sent_at,
                            ))
                        listing = listing.model_copy(
                            update={
                                "source": record.source,
                                "source_listing_id": record.source_listing_id,
                            }
                        )
                        update_record_from_listing(record, listing)
                        record.last_seen_at = email.sent_at
                    import json

                    record.opportunity_score = opportunity.score
                    record.opportunity_tier = opportunity.tier.value
                    record.is_shortlisted = opportunity.shortlisted
                    record.scoring_reasons = json.dumps(opportunity.reasons)
                    record.scoring_cautions = json.dumps(opportunity.cautions)
                    record.opportunity_scored_at = datetime.now(UTC)
                session.add(BackfillReceipt(
                    message_id=email.message_id, observed_at=email.sent_at
                ))
        except Exception as error:
            counts["errors"] += 1
            print(f"Historical message skipped ({type(error).__name__}).")
    return counts


def _run() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--query", default=DEFAULT_QUERY)
    args = parser.parse_args()
    engine = create_database_engine()
    try:
        initialize_database(engine)
        repository = ListingRepository(sessionmaker(engine, expire_on_commit=False))
        client = GmailClient(build_gmail_service(authenticate_gmail()))
        counts = backfill(
            client, repository, HardFilterEngine(load_search_profile("config/search_profile.yaml")),
            query=args.query,
        )
        for name, count in sorted(counts.items()):
            print(f"{name}: {count}")
        print(f"Unique inventory: {len(repository.list_listings())}")
        return int(bool(counts["errors"]))
    finally:
        engine.dispose()


def main() -> int:
    try:
        with delivery_lock():
            return _run()
    except PermissionError:
        print("Another run is already active; retry backfill after it completes.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
