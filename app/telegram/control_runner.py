"""Run the dedicated local Telegram follow-up control worker."""

import argparse
import logging
import sys
from pathlib import Path

from sqlalchemy.orm import sessionmaker

from app.database import create_database_engine, initialize_database
from app.recommendations.decisions import BuyerDecisionService
from app.recommendations.followup import BuyerFollowupService
from app.telegram.client import TelegramClient
from app.telegram.control import (
    TelegramControlService,
    TelegramControlStateService,
    TelegramControlWorker,
)
from app.telegram.settings import TelegramSettings
from app.telegram.top20 import Top20Browser

_DATABASE_PATH = Path("data/property_radar.db")


def main(argv: list[str] | None = None) -> int:
    """Start long polling only when explicitly invoked without ``--dry-run``."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true")
    arguments = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if arguments.dry_run:
        print("Dry run: Telegram control worker was not started; no updates were consumed.")
        return 0

    settings = TelegramSettings.from_environment()
    allowed_user_ids = settings.require_allowed_user_ids()
    engine = create_database_engine(f"sqlite:///{_DATABASE_PATH.as_posix()}")
    try:
        initialize_database(engine)
        factory = sessionmaker(engine, expire_on_commit=False)
        client = TelegramClient(settings)
        worker = TelegramControlWorker(
            client,
            TelegramControlService(
                BuyerFollowupService(factory),
                client,
                allowed_user_id=settings.allowed_user_id,
                allowed_user_ids=allowed_user_ids if settings.shared_mode_requested else (),
                buyer_labels=dict(settings.buyer_labels),
                top20=Top20Browser(
                    client, BuyerFollowupService(factory),
                    BuyerDecisionService(factory, allowed_user_ids),
                    labels=dict(settings.buyer_labels),
                ),
            ),
            TelegramControlStateService(factory),
        )
        worker.run_forever()
        return 0
    finally:
        engine.dispose()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    raise SystemExit(main())
