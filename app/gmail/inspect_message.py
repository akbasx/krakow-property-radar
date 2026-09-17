"""Developer CLI for full read-only inspection of one normalized Gmail message."""

import argparse
import sys
from collections.abc import Sequence

from app.gmail.auth import GmailAuthenticationError, authenticate_gmail
from app.gmail.client import GmailClient, GmailClientError
from app.gmail.models import NormalizedEmail
from app.gmail.normalizer import normalize_gmail_message
from app.gmail.service import build_gmail_service


class GmailInspectionError(RuntimeError):
    """Raised when a Gmail response cannot be inspected safely."""


def inspect_message(client: GmailClient, message_id: str) -> str:
    """Fetch, validate, normalize, and render one Gmail message without mutation."""

    raw_message = client.fetch_message(message_id)
    if not isinstance(raw_message.get("id"), str) or not isinstance(
        raw_message.get("payload"), dict
    ):
        raise GmailInspectionError("Gmail returned a malformed message response.")
    return render_normalized_email(normalize_gmail_message(raw_message))


def render_normalized_email(email: NormalizedEmail) -> str:
    """Render all normalized metadata and full available bodies for diagnostics."""

    sent_at = email.sent_at.isoformat() if email.sent_at is not None else "Not available"
    lines = [
        f"Message ID: {email.message_id}",
        f"Thread ID: {email.thread_id or 'Not available'}",
        f"Sender: {email.sender or 'Not available'}",
        f"Recipient: {email.recipient or 'Not available'}",
        f"Subject: {email.subject or 'Not available'}",
        f"Date: {sent_at}",
        f"Snippet: {email.snippet or 'Not available'}",
        "",
        "=== TEXT BODY ===",
        email.text_body if email.text_body is not None else "Not available",
        "",
        "=== HTML BODY ===",
        email.html_body if email.html_body is not None else "Not available",
    ]
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    """Run an explicitly invoked, read-only full-message diagnostic."""

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(
        description="Inspect one Gmail message through the normalized email model."
    )
    parser.add_argument("--message-id", required=True, help="Gmail message ID")
    arguments = parser.parse_args(argv)

    try:
        credentials = authenticate_gmail()
        client = GmailClient(build_gmail_service(credentials))
        print(inspect_message(client, arguments.message_id))
    except (GmailAuthenticationError, GmailClientError, GmailInspectionError) as error:
        parser.exit(status=1, message=f"Error: {error}\n")
    return 0


if __name__ == "__main__":
    main()
