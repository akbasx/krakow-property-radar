"""Explicit Gmail Desktop OAuth authentication."""

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow

from app.gmail.settings import GmailSettings


class GmailAuthenticationError(RuntimeError):
    """Sanitized Gmail authentication failure."""


def authenticate_gmail(settings: GmailSettings | None = None) -> Credentials:
    """Load, refresh, or explicitly obtain read-only Gmail credentials."""

    settings = settings or GmailSettings()
    if not settings.credentials_path.is_file():
        raise GmailAuthenticationError(
            f"Gmail OAuth credentials file is missing: {settings.credentials_path}"
        )

    try:
        credentials = _load_saved_credentials(settings)
        if credentials is not None and credentials.valid:
            return credentials
        if credentials is not None and credentials.expired and credentials.refresh_token:
            credentials.refresh(Request())
        else:
            flow = InstalledAppFlow.from_client_secrets_file(
                str(settings.credentials_path), scopes=list(settings.scopes)
            )
            credentials = flow.run_local_server(port=0)
        _save_credentials(credentials, settings)
        return credentials
    except Exception:
        raise GmailAuthenticationError("Gmail read-only authentication failed.") from None


def _load_saved_credentials(settings: GmailSettings) -> Credentials | None:
    if not settings.token_path.is_file():
        return None
    return Credentials.from_authorized_user_file(
        str(settings.token_path), scopes=list(settings.scopes)
    )


def _save_credentials(credentials: Credentials, settings: GmailSettings) -> None:
    settings.token_path.parent.mkdir(parents=True, exist_ok=True)
    settings.token_path.write_text(credentials.to_json(), encoding="utf-8")
