"""Paths and fixed read-only scope for Gmail OAuth."""

from dataclasses import dataclass
from pathlib import Path

GMAIL_READONLY_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"


@dataclass(frozen=True, slots=True)
class GmailSettings:
    """Local OAuth files used only by explicit Gmail commands."""

    credentials_path: Path = Path("secrets/gmail_credentials.json")
    token_path: Path = Path("secrets/gmail_token.json")
    scopes: tuple[str, ...] = (GMAIL_READONLY_SCOPE,)

