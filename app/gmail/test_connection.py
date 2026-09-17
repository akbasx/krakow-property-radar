"""Explicit read-only Gmail OAuth and profile connectivity check."""

from app.gmail.auth import authenticate_gmail
from app.gmail.client import GmailClient
from app.gmail.service import build_gmail_service


def main() -> None:
    """Authenticate explicitly and print only the account address."""

    credentials = authenticate_gmail()
    client = GmailClient(build_gmail_service(credentials))
    account = client.get_profile_email() or "authenticated account"
    print(f"Gmail read-only connection successful for {account}.")


if __name__ == "__main__":
    main()

