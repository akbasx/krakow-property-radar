"""Manual production runner for the read-only Gmail property-alert pipeline."""

import argparse
import hashlib
import sys
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path

from sqlalchemy import Engine, select
from sqlalchemy.orm import sessionmaker

from app.config_loader import load_search_profile
from app.database import (
    DEFAULT_DATABASE_URL,
    ListingRepository,
    create_database_engine,
    initialize_database,
)
from app.database.conversion import record_to_listing
from app.database.models import ListingRecord, PropertyClusterMember
from app.deduplication import MatchType, compare_listings
from app.events import ListingEventType, detect_listing_event
from app.filters import FilterDecision, HardFilterEngine
from app.gmail import GmailClient, GmailEmailIngestionProvider, authenticate_gmail
from app.gmail.service import build_gmail_service
from app.models.property_listing import PropertyListing
from app.monitoring.service import MonitoringResult, monitor_provider
from app.scoring import OpportunityScorer, OpportunityTier
from app.telegram import TelegramClient, TelegramNotificationService, TelegramSettings
from app.telegram.controls import build_followup_keyboard
from app.telegram.notification_family import (
    FAMILY_SUPPRESSION_REASON,
    NotificationFamilyService,
    representative_key,
)
from app.telegram.policy import (
    DUPLICATE_NEW_REASON,
    LOW_PRIORITY_REASON,
    NotificationPolicy,
    NotificationPolicyResult,
)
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
    filter_reasons: tuple[str, ...]
    would_persist: bool
    event_type: ListingEventType | None
    score: int | None
    tier: OpportunityTier | None
    scoring_reasons: tuple[str, ...]
    scoring_cautions: tuple[str, ...]
    confirmed_cluster_id: int | None
    possible_duplicate_ids: tuple[int, ...]
    telegram_action: str
    telegram_reason: str

    @property
    def would_notify(self) -> bool | None:
        """Compatibility view retained for callers of the original dry-run result."""

        if self.event_type is None:
            return None
        return self.telegram_action == "WOULD_SEND"


@dataclass(slots=True)
class GmailRunSummary:
    """Operational counters and isolated failures for one Gmail batch."""

    processed_messages: int = 0
    supported_messages: int = 0
    parsed_listings: int = 0
    parsed_by_source: Counter[str] = field(default_factory=Counter)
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
    telegram_actions: Counter[str] = field(default_factory=Counter)
    policy_skips: list[tuple[str, str]] = field(default_factory=list)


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
    notification_policy = NotificationPolicy(filter_engine.profile)
    scorer = OpportunityScorer(filter_engine.profile)
    eligible_results: list[tuple[MonitoringResult, datetime | None]] = []
    predicted_results: dict[int, MonitoringResult] = {}
    if not dry_run and repository is not None and notification_service is not None:
        _retry_pending_notifications(
            repository, notification_service, filter_engine, summary
        )
    for email_result in ingestion_provider.fetch_email_results():
        summary.processed_messages += 1
        if email_result.parser_name is not None:
            summary.supported_messages += 1
        summary.errors.extend(
            f"Message {email_result.message_id}: {error}" for error in email_result.errors
        )
        for listing in email_result.listings:
            summary.parsed_listings += 1
            summary.parsed_by_source[listing.source] += 1
            try:
                if dry_run:
                    monitoring_result = _predict_monitoring_result(
                        listing, filter_engine, repository, scorer
                    )
                    duplicate_context = _predict_duplicate_context(repository, listing)
                    monitoring_result = MonitoringResult(
                        listing=monitoring_result.listing,
                        filter_result=monitoring_result.filter_result,
                        listing_event=monitoring_result.listing_event,
                        persistence_skipped=monitoring_result.persistence_skipped,
                        persistence_skip_reason=monitoring_result.persistence_skip_reason,
                        opportunity_score=monitoring_result.opportunity_score,
                        cross_source_duplicate=duplicate_context.cross_source_duplicate,
                    )
                    policy_result = notification_policy.evaluate(monitoring_result)
                    event = monitoring_result.listing_event
                    action = _telegram_action(policy_result)
                    if _has_pending_notification(repository, listing):
                        action = "WOULD_RETRY"
                        policy_result = type(policy_result)(
                            False, "A pending Telegram notification would be retried."
                        )
                    summary.telegram_actions[action] += 1
                    opportunity = monitoring_result.opportunity_score
                    summary.dry_run_results.append(
                        DryRunListingResult(
                            message_id=email_result.message_id,
                            parser_name=email_result.parser_name or "Unknown",
                            listing=listing,
                            filter_decision=monitoring_result.filter_result.decision,
                            filter_reasons=tuple(monitoring_result.filter_result.reasons),
                            would_persist=not monitoring_result.persistence_skipped,
                            event_type=event.event_type if event is not None else None,
                            score=opportunity.score if opportunity else None,
                            tier=opportunity.tier if opportunity else None,
                            scoring_reasons=tuple(opportunity.reasons) if opportunity else (),
                            scoring_cautions=tuple(opportunity.cautions) if opportunity else (),
                            confirmed_cluster_id=duplicate_context.confirmed_cluster_id,
                            possible_duplicate_ids=duplicate_context.possible_duplicate_ids,
                            telegram_action=action,
                            telegram_reason=(
                                policy_result.skipped_reason or "Eligible notification."
                            ),
                        )
                    )
                    if action == "WOULD_SEND":
                        predicted_results[len(summary.dry_run_results) - 1] = monitoring_result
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
                policy_result = notification_policy.evaluate(monitoring_result)
                if not policy_result.should_notify:
                    summary.telegram_skipped += 1
                    summary.policy_skips.append(
                        (
                            f"{listing.source}:{listing.source_listing_id}",
                            policy_result.skipped_reason or "Notification policy suppressed alert.",
                        )
                    )
                    continue

                eligible_results.append((monitoring_result, email_result.observed_at))
            except Exception as error:
                summary.errors.append(
                    f"Listing {listing.source}/{listing.source_listing_id}: processing "
                    f"failed ({type(error).__name__}: {_safe_error(error)})."
                )
    if repository is not None and predicted_results:
        family = NotificationFamilyService(
            repository, filter_engine.profile, incoming=predicted_results.values()
        )
        for index, result in sorted(predicted_results.items(), key=lambda item: (
            representative_key(family.member_for_result(item[1]))
        )):
            member = family.member_for_result(result)
            decision = family.evaluate(member)
            if decision.should_notify:
                family.record_success(member)  # Simulated delivery; no database writes.
            else:
                summary.dry_run_results[index] = replace(
                    summary.dry_run_results[index], telegram_action="SILENT",
                    telegram_reason=decision.skipped_reason,
                )
                summary.telegram_actions["WOULD_SEND"] -= 1
                summary.telegram_actions["SILENT"] += 1
    if eligible_results:
        _deliver_family_candidates(
            eligible_results, repository, notification_service, filter_engine, summary
        )
    return summary


def _deliver_family_candidates(results, repository, notifications, filter_engine, summary):
    """All observations are persisted before selecting the most useful eligible siblings."""

    family = NotificationFamilyService(repository, filter_engine.profile)
    for result, observed_at in sorted(results, key=lambda item: representative_key(
        family.member_for_result(item[0])
    )):
        listing = result.listing
        try:
            member = family.member_for_result(result)
            decision = family.evaluate(member)
            if not decision.should_notify:
                summary.telegram_skipped += 1
                summary.policy_skips.append((
                    f"{listing.source}:{listing.source_listing_id}", decision.skipped_reason
                ))
                continue
            prepared = notifications.prepare(result)
            if prepared.rendered_message is None:
                summary.telegram_skipped += 1
                continue
            pending = repository.enqueue_notification(
                listing, event_key=_notification_event_key(result),
                event_type=prepared.event_type.value,
                rendered_message=prepared.rendered_message,
                created_at=observed_at,
            )
            if pending.status != "DELIVERED":
                try:
                    notifications.send_rendered(
                        pending.rendered_message,
                        reply_markup=_followup_reply_markup(repository, pending.listing_id),
                    )
                except Exception as error:
                    repository.record_notification_attempt(
                        pending.id, delivered=False, error=_safe_error(error)
                    )
                    raise
                repository.record_notification_attempt(pending.id, delivered=True)
                family.record_success(member)
            summary.telegram_sent += 1
            from app.recommendations.service import RecommendationService

            RecommendationService(repository, filter_engine.profile).record_delivery(
                listing, result.opportunity_score
            )
        except Exception as error:
            summary.errors.append(
                f"Listing {listing.source}/{listing.source_listing_id}: processing "
                f"failed ({type(error).__name__}: {_safe_error(error)})."
            )


@dataclass(frozen=True, slots=True)
class _DuplicateContext:
    confirmed_cluster_id: int | None = None
    cross_source_duplicate: bool = False
    possible_duplicate_ids: tuple[int, ...] = ()


def _predict_duplicate_context(
    repository: ListingRepository | None, listing: PropertyListing
) -> _DuplicateContext:
    """Predict production clustering using reads only; never assign membership."""

    if repository is None or not hasattr(repository, "session_factory"):
        return _DuplicateContext()
    with repository.session_factory() as session:
        records = session.scalars(select(ListingRecord).order_by(ListingRecord.id)).all()
        memberships = dict(session.execute(select(
            PropertyClusterMember.listing_id,
            PropertyClusterMember.cluster_id,
        )).all())

    existing = next(
        (
            record for record in records
            if record.source == listing.source
            and record.source_listing_id == listing.source_listing_id
        ),
        None,
    )
    if existing is not None:
        cluster_id = memberships.get(existing.id)
        cluster_members = [
            record for record in records if memberships.get(record.id) == cluster_id
        ] if cluster_id is not None else []
        return _DuplicateContext(
            confirmed_cluster_id=cluster_id,
            cross_source_duplicate=any(
                record.source != listing.source for record in cluster_members
            ),
            possible_duplicate_ids=_possible_duplicate_ids(
                listing, records, memberships, cluster_id
            ),
        )

    clusters: dict[int, list[ListingRecord]] = {}
    for record in records:
        cluster_id = memberships.get(record.id)
        if cluster_id is not None:
            clusters.setdefault(cluster_id, []).append(record)
    candidates = [
        cluster_id
        for cluster_id, members in clusters.items()
        if members and all(
            compare_listings(listing, record_to_listing(member)).auto_cluster
            for member in members
        )
    ]
    confirmed_cluster_id = candidates[0] if len(candidates) == 1 else None
    return _DuplicateContext(
        confirmed_cluster_id=confirmed_cluster_id,
        cross_source_duplicate=confirmed_cluster_id is not None,
        possible_duplicate_ids=_possible_duplicate_ids(
            listing, records, memberships, confirmed_cluster_id
        ),
    )


def _possible_duplicate_ids(
    listing: PropertyListing,
    records: list[ListingRecord],
    memberships: dict[int, int],
    confirmed_cluster_id: int | None,
) -> tuple[int, ...]:
    return tuple(
        record.id
        for record in records
        if record.source != listing.source
        and not (
            confirmed_cluster_id is not None
            and memberships.get(record.id) == confirmed_cluster_id
        )
        and compare_listings(listing, record_to_listing(record)).match_type
        is MatchType.POSSIBLE
    )


def _telegram_action(policy_result: NotificationPolicyResult) -> str:
    """Name each dry-run outcome so an operator can see the suppression cause."""

    should_notify = policy_result.should_notify
    if should_notify:
        return "WOULD_SEND"
    if policy_result.skipped_reason == DUPLICATE_NEW_REASON:
        return "WOULD_SUPPRESS_DUPLICATE"
    if policy_result.skipped_reason == LOW_PRIORITY_REASON:
        return "WOULD_SUPPRESS_LOW_PRIORITY"
    return "SILENT"


def _notification_event_key(result: MonitoringResult) -> str:
    event = result.listing_event
    if event is None:
        raise ValueError("Notification intent requires a listing event.")
    identity = event.current_listing
    value = "|".join(
        (
            identity.source,
            identity.source_listing_id,
            event.event_type.value,
            str(event.previous_price_pln or ""),
            str(event.current_price_pln),
        )
    )
    return hashlib.sha256(value.encode()).hexdigest()


def _has_pending_notification(
    repository: ListingRepository | None, listing: PropertyListing
) -> bool:
    if repository is None or not hasattr(repository, "has_pending_notification"):
        return False
    return repository.has_pending_notification(
        listing.source, listing.source_listing_id
    )


def _retry_pending_notifications(
    repository: ListingRepository,
    notification_service: TelegramNotificationService,
    filter_engine: HardFilterEngine,
    summary: GmailRunSummary,
) -> None:
    for pending in repository.list_pending_notifications():
        try:
            notification_service.send_rendered(
                pending.rendered_message,
                reply_markup=_followup_reply_markup(repository, pending.listing_id),
            )
            repository.record_notification_attempt(pending.id, delivered=True)
            summary.telegram_sent += 1
            filter_result = filter_engine.evaluate(pending.listing)
            if filter_result.decision is not FilterDecision.REJECT:
                opportunity = OpportunityScorer(filter_engine.profile).score(
                    pending.listing, filter_result
                )
                from app.recommendations.service import RecommendationService

                RecommendationService(repository, filter_engine.profile).record_delivery(
                    pending.listing, opportunity
                )
        except Exception as error:
            repository.record_notification_attempt(
                pending.id, delivered=False, error=_safe_error(error)
            )
            summary.errors.append(
                f"Pending notification {pending.id} for "
                f"{pending.listing.source}/{pending.listing.source_listing_id} failed "
                f"({type(error).__name__}: {_safe_error(error)})."
            )


def _safe_error(error: Exception) -> str:
    text = " ".join(str(error).split())
    return text[:500] or "No error detail."


def _followup_reply_markup(repository: ListingRepository, listing_id: int) -> dict[str, object]:
    """Rebuild compact controls from durable identity rather than serialize markup."""

    from app.recommendations.followup import BuyerFollowupService

    snapshot = BuyerFollowupService(repository.session_factory).get(listing_id)
    return build_followup_keyboard(snapshot.listing_id, snapshot.status)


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
        f"Supported alert messages: {summary.supported_messages}",
        f"Parsed listings: {summary.parsed_listings}",
        *(
            f"Parsed {source}: {count}"
            for source, count in sorted(summary.parsed_by_source.items())
        ),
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
        f"WOULD_SEND: {summary.telegram_actions['WOULD_SEND']}",
        "WOULD_SUPPRESS_LOW_PRIORITY: "
        f"{summary.telegram_actions['WOULD_SUPPRESS_LOW_PRIORITY']}",
        "WOULD_SUPPRESS_DUPLICATE: "
        f"{summary.telegram_actions['WOULD_SUPPRESS_DUPLICATE']}",
        f"WOULD_RETRY: {summary.telegram_actions['WOULD_RETRY']}",
        f"SILENT: {summary.telegram_actions['SILENT']}",
        f"Errors: {len(summary.errors)}",
        *(
            f"Policy skip {identity}: {reason}"
            for identity, reason in summary.policy_skips
            if reason.startswith(FAMILY_SUPPRESSION_REASON)
        ),
    ]
    return "\n".join(lines)


def format_dry_run_result(result: DryRunListingResult) -> str:
    """Render one concise dry-run listing prediction."""

    event = result.event_type.value if result.event_type is not None else "UNKNOWN-IN-DRY-RUN"
    listing = result.listing
    location = listing.city + (f" / {listing.district}" if listing.district else "")
    return "\n".join(
        [
            f"Message: {result.message_id}",
            f"Parser: {result.parser_name}",
            f"Source: {listing.source}",
            f"Source ID: {listing.source_listing_id}",
            f"Title: {listing.title}",
            f"URL: {listing.url}",
            f"Location: {location}",
            f"Price: {listing.price_pln} PLN",
            f"Area: {listing.area_m2:g} m²",
            f"Rooms: {listing.rooms}",
            f"Parking: {_optional_bool(listing.has_parking)}",
            f"Construction year: {listing.construction_year or 'unknown'}",
            f"Filter: {result.filter_decision.value}",
            f"Filter reasons: {_items(result.filter_reasons)}",
            f"Score: {result.score if result.score is not None else 'not scored'}",
            f"Tier: {result.tier.value if result.tier else 'not scored'}",
            f"Scoring reasons: {_items(result.scoring_reasons)}",
            f"Scoring cautions: {_items(result.scoring_cautions)}",
            f"Would persist: {_yes_no(result.would_persist)}",
            f"Would event: {event}",
            f"Confirmed cluster ID: {result.confirmed_cluster_id or 'none'}",
            f"POSSIBLE duplicate listing IDs: {_items(result.possible_duplicate_ids)}",
            f"Telegram action: {result.telegram_action}",
            f"Telegram reason: {result.telegram_reason}",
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
                policy=NotificationPolicy(profile),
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
    database_path = DEFAULT_SQLITE_PATH.resolve().as_posix()
    engine = create_database_engine(
        f"sqlite:///file:{database_path}?mode=ro&uri=true"
    )
    repository = ListingRepository(sessionmaker(engine, expire_on_commit=False))
    return repository, engine


def _yes_no(value: bool) -> str:
    return "yes" if value else "no"


def _optional_bool(value: bool | None) -> str:
    return "unknown" if value is None else _yes_no(value)


def _items(values: Sequence[object]) -> str:
    return "; ".join(map(str, values)) if values else "none"


if __name__ == "__main__":
    raise SystemExit(main())
