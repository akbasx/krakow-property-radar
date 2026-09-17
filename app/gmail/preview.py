"""Explicit read-only Gmail metadata search preview."""

import argparse

from app.gmail.auth import authenticate_gmail
from app.gmail.client import GmailClient
from app.gmail.normalizer import normalize_gmail_message
from app.gmail.service import build_gmail_service

DEFAULT_QUERY = "newer_than:7d"


def main() -> None:
    """Search Gmail and print limited normalized metadata, never message bodies."""

    parser = argparse.ArgumentParser(description="Preview read-only Gmail message metadata.")
    parser.add_argument("--query", default=DEFAULT_QUERY, help="Gmail search query")
    parser.add_argument("--max-results", type=int, default=5, help="Maximum messages")
    arguments = parser.parse_args()

    credentials = authenticate_gmail()
    client = GmailClient(build_gmail_service(credentials))
    message_ids = client.search_message_ids(arguments.query, arguments.max_results)
    for message_id in message_ids:
        email = normalize_gmail_message(client.fetch_message(message_id))
        sent_at = email.sent_at.isoformat() if email.sent_at is not None else "Unknown"
        print(f"Sender: {email.sender or 'Unknown'}")
        print(f"Subject: {email.subject or '(no subject)'}")
        print(f"Date: {sent_at}")
        print(f"Message ID: {email.message_id}")
        print()


if __name__ == "__main__":
    main()

