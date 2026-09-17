"""Manual production runner for the read-only Gmail property-alert pipeline."""

import argparse
import sys
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import Engine
from sqlalchemy.orm import sessionmaker

from app.config_loader import load_search_profile
from app.database import (
    DEFAULT_DATABASE_URL,
    ListingRepository,
    create_database_engine,
    initialize_database,
)
from app.events import ListingEventType, detect_listing_event
from app.filters import FilterDecision, HardFilterEngine
from app.gmail import GmailClient, GmailEmailIngestionProvider, authenticate_gmail
from app.gmail.service import build_gmail_service
from app.models.property_listing import PropertyListing
from app.monitoring.service import MonitoringResult, monitor_provider
from app.scoring import OpportunityScorer, OpportunityTier
from app.telegram import TelegramClient, TelegramNotificationService, TelegramSettings
from app.telegram.policy import NotificationPolicy
from app.translation import (
    TitleTranslationService,
    TranslationSettings,
    create_translation_provider,
)

DEFAULT_GMAIL_QUERY = (
    "in:anywhere newer_than:7d "
    "{from:zapisane-wyszukiwania@alerts.otodom.pl from:powiadomienia@gratka.pl "
    "from:powiadomienia@morizon.pl from:support@nieruchomosci-online.pl}"
)
DEFAULT_MAX_RESULTS = 20
DEFAULT_PROFILE_PATH = Path("config/search_profile.yaml")
DEFAULT_SQLITE_PATH = Path("data/property_radar.db")


@dataclass(frozen=True, slots=True)
class DryRunListingResult:
    """One non-mutating prediction printed during a dry run."""

    message_id: str
    parser_name: str
    listing: PropertyListing
    filter_decision: FilterDecision
    would_persist: bool
    event_type: ListingEventType | None
    would_notify: bool | None


@dataclass(slots=True)
class GmailRunSummary:
    """Operational counters and isolated failures for one Gmail batch."""

    processed_messages: int = 0
    parsed_listings: int = 0
    event_counts: Counter[ListingEventType] = field(default_factory=Counter)
    unknown_events: int = 0
    filter_counts: Counter[FilterDecision] = field(default_factory=Counter)
    telegram_sent: int = 0
    telegram_skipped: int = 0
    errors: list[str] = field(default_factory=list)
    dry_run_results: list[DryRunListingResult] = field(default_factory=list)
    shortlisted: int = 0
    highly_recommended: int = 0
    worth_reviewing: int = 0


@dataclass(frozen=True, slots=True)
class _SingleListingProvider:
    listing: PropertyListing
    provider_name: str = "gmail-runner"

    def fetch_listings(self) -> list[PropertyListing]:
        return [self.listing]


def run_gmail_batch(
    ingestion_provider: GmailEmailIngestionProvider,
    filter_engine: HardFilterEngine,
    repository: ListingRepository | None,
    notification_service: TelegramNotificationService | None,
    *,
    dry_run: bool,
) -> GmailRunSummary:
    """Run the existing layers with per-message and per-listing failure isolation."""

    summary = GmailRunSummary()
    notification_policy = NotificationPolicy()
    scorer = OpportunityScorer(filter_engine.profile)
    for email_result in ingestion_provider.fetch_email_results():
        summary.processed_messages += 1
        summary.errors.extend(
            f"Message {email_result.message_id}: {error}" for error in email_result.errors
        )
        for listing in email_result.listings:
            summary.parsed_listings += 1
            try:
                if dry_run:
                    monitoring_result = _predict_monitoring_result(
                        listing, filter_engine, repository, scorer
                    )
                    policy_result = notification_policy.evaluate(monitoring_result)
                    event = monitoring_result.listing_event
                    summary.dry_run_results.append(
                        DryRunListingResult(
                            message_id=email_result.message_id,
                            parser_name=email_result.parser_name or "Unknown",
                            listing=listing,
                            filter_decision=monitoring_result.filter_result.decision,
                            would_persist=not monitoring_result.persistence_skipped,
                            event_type=event.event_type if event is not None else None,
                            would_notify=(
                                policy_result.should_notify if event is not None else None
                            ),
                        )
                    )
                    _record_monitoring_result(summary, monitoring_result)
                    summary.telegram_skipped += 1
                    continue

                if repository is None or notification_service is None:
                    message = "Normal mode requires persistence and notification services."
                    raise RuntimeError(message)
                monitoring_result = monitor_provider(
                    _SingleListingProvider(listing), filter_engine, repository, scorer=scorer,
                    observed_at=email_result.observed_at,
                )[0]
                _record_monitoring_result(summary, monitoring_result)
                notification_result = notification_service.notify(monitoring_result)
                if notification_result.sent:
                    summary.telegram_sent += 1
                    from app.recommendations.service import RecommendationService

                    RecommendationService(repository, filter_engine.profile).record_delivery(
                        monitoring_result.listing, monitoring_result.opportunity_score
                    )
                else:
                    summary.telegram_skipped += 1
            except Exception as error:
                summary.errors.append(
                    f"Listing {listing.source_listing_id}: processing failed "
                    f"({type(error).__name__})."
                )
    return summary


def _predict_monitoring_result(
    listing: PropertyListing,
    filter_engine: HardFilterEngine,
    repository: ListingRepository | None,
    scorer: OpportunityScorer,
) -> MonitoringResult:
    filter_result = filter_engine.evaluate(listing)
    if filter_result.decision is FilterDecision.REJECT:
        return MonitoringResult(
            listing=listing,
            filter_result=filter_result,
            listing_event=None,
            persistence_skipped=True,
            persistence_skip_reason="Listing was rejected by hard filters.",
            opportunity_score=None,
        )

    opportunity = scorer.score(listing, filter_result)
    event = None
    if repository is not None:
        previous = repository.get_listing(listing.source, listing.source_listing_id)
        event = detect_listing_event(listing, previous)
    return MonitoringResult(
        listing=listing,
        filter_result=filter_result,
        listing_event=event,
        persistence_skipped=False,
        persistence_skip_reason=None,
        opportunity_score=opportunity,
    )


def _record_monitoring_result(
    summary: GmailRunSummary, result: MonitoringResult
) -> None:
    summary.filter_counts[result.filter_result.decision] += 1
    opportunity = result.opportunity_score
    if opportunity is not None and opportunity.shortlisted:
        summary.shortlisted += 1
        if opportunity.tier is OpportunityTier.HIGHLY_RECOMMENDED:
            summary.highly_recommended += 1
        elif opportunity.tier is OpportunityTier.WORTH_REVIEWING:
            summary.worth_reviewing += 1
    if result.listing_event is None:
        if not result.persistence_skipped:
            summary.unknown_events += 1
        return
    summary.event_counts[result.listing_event.event_type] += 1


def format_summary(summary: GmailRunSummary) -> str:
    """Render compact stable counters for terminal operation."""

    lines = [
        f"Processed Gmail messages: {summary.processed_messages}",
        f"Parsed listings: {summary.parsed_listings}",
        f"NEW: {summary.event_counts[ListingEventType.NEW]}",
        f"PRICE_DROP: {summary.event_counts[ListingEventType.PRICE_DROP]}",
        f"PRICE_INCREASE: {summary.event_counts[ListingEventType.PRICE_INCREASE]}",
        f"UNCHANGED: {summary.event_counts[ListingEventType.UNCHANGED]}",
        f"UNKNOWN-IN-DRY-RUN: {summary.unknown_events}",
        f"MATCH: {summary.filter_counts[FilterDecision.MATCH]}",
        f"REVIEW: {summary.filter_counts[FilterDecision.REVIEW]}",
        f"REJECT: {summary.filter_counts[FilterDecision.REJECT]}",
        f"SHORTLISTED: {summary.shortlisted}",
        f"HIGHLY_RECOMMENDED: {summary.highly_recommended}",
        f"WORTH_REVIEWING: {summary.worth_reviewing}",
        f"Telegram sent: {summary.telegram_sent}",
        f"Telegram skipped: {summary.telegram_skipped}",
        f"Errors: {len(summary.errors)}",
    ]
    return "\n".join(lines)


def format_dry_run_result(result: DryRunListingResult) -> str:
    """Render one concise dry-run listing prediction."""

    event = result.event_type.value if result.event_type is not None else "UNKNOWN-IN-DRY-RUN"
    notify = "unknown" if result.would_notify is None else _yes_no(result.would_notify)
    return "\n".join(
        [
            f"Message: {result.message_id}",
            f"Parser: {result.parser_name}",
            f"Listing: {result.listing.title}",
            f"Source ID: {result.listing.source_listing_id}",
            f"Filter: {result.filter_decision.value}",
            f"Would persist: {_yes_no(result.would_persist)}",
            f"Would event: {event}",
            f"Would notify: {notify}",
        ]
    )


def main(argv: Sequence[str] | None = None) -> int:
    """Build production dependencies and run one explicit Gmail monitoring batch."""

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    arguments = parse_runner_arguments(argv)

    engine: Engine | None = None
    try:
        profile = load_search_profile(DEFAULT_PROFILE_PATH)
        filter_engine = HardFilterEngine(profile)
        gmail_client = GmailClient(build_gmail_service(authenticate_gmail()))
        ingestion_provider = GmailEmailIngestionProvider(
            gmail_client,
            query=arguments.query,
            max_results=arguments.max_results,
        )

        if arguments.dry_run:
            repository, engine = _existing_repository()
            notification_service = None
        else:
            engine = create_database_engine(DEFAULT_DATABASE_URL)
            initialize_database(engine)
            repository = ListingRepository(sessionmaker(engine, expire_on_commit=False))
            telegram_settings = TelegramSettings.from_environment()
            translation_settings = TranslationSettings.from_environment()
            translation_service = TitleTranslationService(
                repository,
                create_translation_provider(translation_settings),
            )
            notification_service = TelegramNotificationService(
                TelegramClient(telegram_settings),
                translation_service=translation_service,
            )

        summary = run_gmail_batch(
            ingestion_provider,
            filter_engine,
            repository,
            notification_service,
            dry_run=arguments.dry_run,
        )
        if arguments.dry_run:
            for result in summary.dry_run_results:
                print(format_dry_run_result(result))
                print()
        for error in summary.errors:
            print(f"Error: {error}", file=sys.stderr)
        print(format_summary(summary))
        return 1 if summary.errors else 0
    finally:
        if engine is not None:
            engine.dispose()


def parse_runner_arguments(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """Parse runner options without constructing any external service."""

    parser = argparse.ArgumentParser(description="Run Gmail property monitoring once.")
    parser.add_argument("--query", default=DEFAULT_GMAIL_QUERY, help="Gmail search query")
    parser.add_argument("--max-results", type=int, default=DEFAULT_MAX_RESULTS)
    parser.add_argument("--dry-run", action="store_true")
    return parser.parse_args(argv)


def _existing_repository() -> tuple[ListingRepository | None, Engine | None]:
    if not DEFAULT_SQLITE_PATH.is_file():
        return None, None
    engine = create_database_engine(DEFAULT_DATABASE_URL)
    repository = ListingRepository(sessionmaker(engine, expire_on_commit=False))
    return repository, engine


def _yes_no(value: bool) -> str:
    return "yes" if value else "no"


if __name__ == "__main__":
    raise SystemExit(main())
