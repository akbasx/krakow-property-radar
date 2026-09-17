"""Isolated read-only Gmail API operations."""

from typing import Any

from googleapiclient.errors import HttpError


class GmailClientError(RuntimeError):
    """Sanitized Gmail API operation failure."""


class GmailClient:
    """Perform only read-only Gmail API requests."""

    def __init__(self, service: Any) -> None:
        self._service = service

    def search_message_ids(self, query: str, max_results: int = 20) -> list[str]:
        """Return message IDs matching a configurable Gmail search query."""

        if max_results <= 0:
            raise ValueError("max_results must be positive.")
        try:
            response = (
                self._service.users()
                .messages()
                .list(userId="me", q=query, maxResults=max_results)
                .execute()
            )
            return [
                message["id"]
                for message in response.get("messages", [])
                if isinstance(message, dict) and isinstance(message.get("id"), str)
            ]
        except Exception:
            raise GmailClientError("Gmail message search failed.") from None

    def fetch_message(self, message_id: str) -> dict[str, Any]:
        """Fetch one full Gmail message without modifying it."""

        try:
            response = (
                self._service.users()
                .messages()
                .get(userId="me", id=message_id, format="full")
                .execute()
            )
            if not isinstance(response, dict):
                raise TypeError
            return response
        except HttpError as error:
            if error.resp.status == 404:
                raise GmailMessageNotFoundError(
                    f"Gmail message was not found: {message_id}"
                ) from None
            raise GmailClientError("Gmail message retrieval failed.") from None

        except Exception:
            raise GmailClientError("Gmail message retrieval failed.") from None

    def iter_message_ids(self, query: str):
        """Page through authorized search results, rejecting repeated page tokens."""

        token = None
        tokens: set[str] = set()
        seen: set[str] = set()
        while True:
            try:
                response = self._service.users().messages().list(
                    userId="me", q=query, maxResults=500, pageToken=token
                ).execute()
                for item in response.get("messages", []):
                    identity = item["id"]
                    if identity not in seen:
                        seen.add(identity)
                        yield identity
                token = response.get("nextPageToken")
                if not token:
                    return
                if token in tokens:
                    raise ValueError("Repeated page token")
                tokens.add(token)
            except Exception:
                raise GmailClientError("Historical Gmail search failed.") from None

    def get_profile_email(self) -> str | None:
        """Return the authenticated account address through a harmless profile lookup."""

        try:
            response = self._service.users().getProfile(userId="me").execute()
            email = response.get("emailAddress")
            return email if isinstance(email, str) else None
        except Exception:
            raise GmailClientError("Gmail profile lookup failed.") from None


class GmailMessageNotFoundError(GmailClientError):
    """Raised when Gmail has no message with the requested ID."""
