"""Explicit opt-in Telegram connectivity check."""

from app.telegram.client import TelegramClient
from app.telegram.settings import TelegramSettings


def main() -> None:
    """Send one test message using explicitly configured credentials."""

    settings = TelegramSettings.from_environment()
    TelegramClient(settings).send_message("Krakow Property Radar connection test.")
    print("Telegram connection test completed successfully.")


if __name__ == "__main__":
    main()

