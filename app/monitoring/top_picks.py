"""Preview known recent candidates; delivery requires explicit --send."""

import argparse
import os
import sys
from contextlib import ExitStack
from pathlib import Path

from sqlalchemy.orm import sessionmaker

from app.config_loader import load_search_profile
from app.database import ListingRepository, create_database_engine, initialize_database
from app.recommendations.lock import delivery_lock
from app.recommendations.service import RecommendationService, RecommendationSettings


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=5)
    parser.add_argument("--min-score", type=int, default=65)
    parser.add_argument("--send", action="store_true")
    args = parser.parse_args(argv)
    if args.limit <= 0 or not 65 <= args.min_score <= 100:
        parser.error("Use a positive limit and min-score between 65 and 100.")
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
            repository, load_search_profile("config/search_profile.yaml"),
            RecommendationSettings.from_environment(),
        )
        candidates = service.candidates(limit=args.limit, min_score=args.min_score)
        print("Rank | Score | Category | Tier | Type | Location | Price | Area | "
              "Rooms | Source | Last Seen | Title")
        for rank, candidate in enumerate(candidates, 1):
            listing = candidate.listing
            location = ", ".join(
                part for part in (listing.district, listing.city) if part
            )
            print(f"{rank} | {candidate.opportunity.score} | {candidate.category} | "
                  f"{candidate.opportunity.tier} | "
                  f"{listing.property_type} | {location} | {listing.price_pln:,} PLN | "
                  f"{listing.area_m2:g} m² | {listing.rooms} | {listing.source} | "
                  f"{candidate.last_seen.isoformat()} | {listing.title}")
            if candidate.translated_title_tr:
                print(f"  🇹🇷 {candidate.translated_title_tr}")
        if not candidates:
            print("No eligible unrecommended Top Picks in recently seen inventory.")
        if args.send and candidates:
            from app.telegram import TelegramClient, TelegramSettings
            from app.translation import (
                TitleTranslationService,
                TranslationSettings,
                create_translation_provider,
            )

            translation = TitleTranslationService(
                repository, create_translation_provider(TranslationSettings.from_environment())
            )
            count = service.send(
                candidates, TelegramClient(TelegramSettings.from_environment()),
                translation=translation,
            )
            print(f"Recommendations delivered: {count}")
        return 0
    finally:
        engine.dispose()
        stack.close()


if __name__ == "__main__":
    raise SystemExit(main())
