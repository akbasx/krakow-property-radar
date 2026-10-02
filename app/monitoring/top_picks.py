"""Preview known recent candidates; delivery requires explicit --send."""

import argparse
import os
import sys
from contextlib import ExitStack
from pathlib import Path

from sqlalchemy.orm import sessionmaker

from app.analytics import relative_label_text
from app.config_loader import load_search_profile
from app.database import ListingRepository, create_database_engine, initialize_database
from app.models.property_listing import PropertyType
from app.recommendations.lock import delivery_lock
from app.recommendations.service import RecommendationService, RecommendationSettings
from app.telegram.presentation import condition_label, source_label

TABLE_HEADER = (
    "DB ID | Personal | Buyer score | Confidence | Recommendation | Type | Location | "
    "Price | Area | Rooms | Source | Title"
)


def format_candidates(candidates) -> str:
    """Render one ranked candidate group without changing its selection order."""

    lines = [TABLE_HEADER]
    for candidate in candidates:
        listing = candidate.listing
        location = ", ".join(
            part for part in (listing.district, listing.city) if part
        )
        assessment = candidate.buyer_assessment
        assert assessment is not None
        lines.append(
            f"{candidate.database_id} | {assessment.personal_score} | {assessment.ranking_score} | "
            f"{assessment.confidence} | {assessment.recommendation_class} | "
            f"{listing.property_type} | {location} | "
            f"{listing.price_pln:,} PLN | {listing.area_m2:g} m² | "
            f"{listing.rooms} | {source_label(listing.source)} | {listing.title}"
        )
        if candidate.translated_title_tr:
            lines.append(f"  🇹🇷 {candidate.translated_title_tr}")
        lines.append(
            f"  Positives: {'; '.join(assessment.positives[:3]) or 'None recorded'}"
        )
        lines.append(f"  Condition: {condition_label(assessment.detected_condition)}")
        if assessment.cautions:
            lines.append(f"  Cautions: {'; '.join(assessment.cautions[:3])}")
        if candidate.confirmed_cluster_size > 1:
            lines.append(
                "  Duplicate context: representative of confirmed cluster "
                f"({candidate.confirmed_cluster_size} source records)"
            )
        lines.extend(_format_market_context(candidate.market_context))
    if not candidates:
        lines.append("No eligible unrecommended candidates in current known inventory.")
    return "\n".join(lines)


def _format_market_context(context) -> list[str]:
    if context is None:
        return ["  Market context: unavailable (insufficient known inventory)"]
    lines = [
        "  Market context: "
        f"{context.listing_price_per_m2:,.0f} PLN/m² vs "
        f"{context.benchmark_median_price_per_m2:,.0f} PLN/m² "
        f"{context.benchmark_scope_label} median",
        f"  {context.delta_percent:+.1f}% | "
        f"{relative_label_text(context.relative_label)} | "
        f"Evidence: {context.evidence_quality.value} | "
        f"n={context.benchmark_sample_size}",
    ]
    if context.sensitivity_material:
        lines.append(
            "  Sensitivity: adjusted median "
            f"{context.duplicate_sensitivity_median:,.0f} PLN/m² | "
            f"n={context.duplicate_sensitivity_sample_size}"
        )
    return lines


def select_daily_balanced(service, *, apartments, houses, min_score=65):
    """Select independent apartment and house groups without cross-filling."""

    apartment_candidates = service.buyer_candidates(
        limit=apartments,
        min_score=min_score,
        property_type=PropertyType.APARTMENT,
    )
    house_candidates = service.buyer_candidates(
        limit=houses,
        min_score=min_score,
        property_type=PropertyType.HOUSE,
    )
    return apartment_candidates, house_candidates


def deliver_candidates(service, repository, candidates):
    """Deliver a selected batch through the existing formatter/send path."""

    from app.telegram import TelegramClient, TelegramSettings
    from app.translation import (
        TitleTranslationService,
        TranslationSettings,
        create_translation_provider,
    )

    translation = TitleTranslationService(
        repository,
        create_translation_provider(TranslationSettings.from_environment()),
    )
    return service.send(
        candidates,
        TelegramClient(TelegramSettings.from_environment()),
        translation=translation,
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=5)
    parser.add_argument("--min-score", type=int, default=65)
    parser.add_argument("--property-type", choices=("apartment", "house"))
    parser.add_argument("--daily-balanced", action="store_true")
    parser.add_argument("--apartments", type=int, default=3)
    parser.add_argument("--houses", type=int, default=3)
    parser.add_argument("--send", action="store_true")
    args = parser.parse_args(argv)
    if args.limit <= 0 or args.apartments <= 0 or args.houses <= 0:
        parser.error("Limits must be positive integers.")
    if not 65 <= args.min_score <= 100:
        parser.error("--min-score must be between 65 and 100.")
    if args.daily_balanced and args.property_type is not None:
        parser.error("--property-type cannot be combined with --daily-balanced.")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    path = Path("data/property_radar.db").resolve()
    if not path.is_file():
        print("No known inventory. Run backfill first.")
        return 0
    url = f"sqlite:///file:{path.as_posix()}?mode=ro&uri=true"
    stack = ExitStack()
    external_lock_held = (
        os.getenv("PROPERTY_RADAR_EXTERNAL_DELIVERY_LOCK") == "daily_top_picks"
    )
    if args.send and not external_lock_held:
        try:
            stack.enter_context(delivery_lock())
        except OSError:
            stack.close()
            print("Another run is already active; skipping.")
            return 0
    engine = create_database_engine() if args.send else create_database_engine(url)
    try:
        if args.send:
            initialize_database(engine)
        repository = ListingRepository(sessionmaker(engine, expire_on_commit=False))
        service = RecommendationService(
            repository,
            load_search_profile("config/search_profile.yaml"),
            RecommendationSettings.from_environment(),
        )
        if args.daily_balanced:
            apartments, houses = select_daily_balanced(
                service,
                apartments=args.apartments,
                houses=args.houses,
                min_score=args.min_score,
            )
            print("=== APARTMENTS ===")
            print(format_candidates(apartments))
            print("\n=== HOUSES ===")
            print(format_candidates(houses))
            print(f"\nApartments selected: {len(apartments)}")
            print(f"Houses selected: {len(houses)}")
            print(f"Total selected: {len(apartments) + len(houses)}")
            candidates = apartments + houses
        else:
            property_type = (
                PropertyType(args.property_type) if args.property_type else None
            )
            candidates = service.buyer_candidates(
                limit=args.limit,
                min_score=args.min_score,
                property_type=property_type,
            )
            print(format_candidates(candidates))
        if args.send and candidates:
            count = deliver_candidates(service, repository, candidates)
            print(f"Recommendations delivered: {count}")
        return 0
    finally:
        engine.dispose()
        stack.close()


if __name__ == "__main__":
    raise SystemExit(main())
