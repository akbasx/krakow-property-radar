"""Read-only Gmail access and normalized email ingestion."""

from app.gmail.auth import GmailAuthenticationError, authenticate_gmail
from app.gmail.client import GmailClient, GmailClientError
from app.gmail.ingestion import GmailEmailIngestionProvider
from app.gmail.models import NormalizedEmail
from app.gmail.normalizer import normalize_gmail_message
from app.gmail.parsers import DemoEmailParser, EmailParser
from app.gmail.settings import GmailSettings

__all__ = [
    "DemoEmailParser",
    "EmailParser",
    "GmailAuthenticationError",
    "GmailClient",
    "GmailClientError",
    "GmailEmailIngestionProvider",
    "GmailSettings",
    "NormalizedEmail",
    "authenticate_gmail",
    "normalize_gmail_message",
]

