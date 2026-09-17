"""Construction of the official Gmail API service."""

from typing import Any

from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build

from app.gmail.client import GmailClientError


def build_gmail_service(credentials: Credentials) -> Any:
    """Build the Gmail v1 service without performing any request immediately."""

    try:
        return build("gmail", "v1", credentials=credentials, cache_discovery=False)
    except Exception:
        raise GmailClientError("Gmail API client initialization failed.") from None
