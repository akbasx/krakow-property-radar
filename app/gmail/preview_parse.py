"""Read-only developer preview of normalized listings parsed from one Gmail message."""

import argparse
import sys
from collections.abc import Sequence

from app.gmail.auth import GmailAuthenticationError, authenticate_gmail
from app.gmail.client import GmailClient, GmailClientError
from app.gmail.normalizer import normalize_gmail_message
from app.gmail.parsers import default_email_parsers
from app.gmail.service import build_gmail_service


def main(argv: Sequence[str] | None = None) -> int:
    """Fetch one email and print normalized listings without persistence or delivery."""

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    argument_parser = argparse.ArgumentParser(
        description="Preview PropertyListing models parsed from one Gmail message."
    )
    argument_parser.add_argument("--message-id", required=True, help="Gmail message ID")
    arguments = argument_parser.parse_args(argv)

    try:
        credentials = authenticate_gmail()
        client = GmailClient(build_gmail_service(credentials))
        email = normalize_gmail_message(client.fetch_message(arguments.message_id))
        parser = next((item for item in default_email_parsers() if item.can_parse(email)), None)
        listings = parser.parse(email) if parser is not None else []
    except (GmailAuthenticationError, GmailClientError) as error:
        argument_parser.exit(status=1, message=f"Error: {error}\n")

    if not listings:
        print("No supported property listings were parsed.")
        return 0
    print(f"Source parser: {type(parser).__name__}")
    print(f"Listings parsed: {len(listings)}")
    for index, listing in enumerate(listings, start=1):
        print(f"=== LISTING {index} ===")
        print(listing.model_dump_json(indent=2))
    return 0


if __name__ == "__main__":
    main()
