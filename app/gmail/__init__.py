"""Read-only Gmail access and normalized email ingestion."""

from app.gmail.auth import GmailAuthenticationError, authenticate_gmail
from app.gmail.client import GmailClient, GmailClientError, GmailMessageNotFoundError
from app.gmail.ingestion import GmailEmailIngestionProvider, ParsedEmailResult
from app.gmail.models import NormalizedEmail
from app.gmail.normalizer import normalize_gmail_message
from app.gmail.parsers import (
    DemoEmailParser,
    EmailParser,
    GratkaEmailParser,
    MorizonEmailParser,
    NieruchomosciOnlineEmailParser,
    OtodomEmailParser,
    default_email_parsers,
)
from app.gmail.settings import GmailSettings

__all__ = [
    "DemoEmailParser",
    "EmailParser",
    "GmailAuthenticationError",
    "GmailClient",
    "GmailClientError",
    "GmailMessageNotFoundError",
    "GmailEmailIngestionProvider",
    "GmailSettings",
    "GratkaEmailParser",
    "MorizonEmailParser",
    "NieruchomosciOnlineEmailParser",
    "NormalizedEmail",
    "OtodomEmailParser",
    "ParsedEmailResult",
    "authenticate_gmail",
    "default_email_parsers",
    "normalize_gmail_message",
]
