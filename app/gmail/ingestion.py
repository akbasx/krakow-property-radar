"""Gmail search-to-parser ingestion without portal-specific assumptions."""

from typing import Any, Protocol

from app.gmail.normalizer import normalize_gmail_message
from app.gmail.parsers import EmailParser, default_email_parsers
from app.models.property_listing import PropertyListing


class GmailReader(Protocol):
    """Read operations required by normalized email ingestion."""

    def search_message_ids(self, query: str, max_results: int = 20) -> list[str]: ...

    def fetch_message(self, message_id: str) -> dict[str, Any]: ...


class GmailEmailIngestionProvider:
    """Search Gmail and pass normalized messages to independent parsers."""

    provider_name = "gmail"

    def __init__(
        self,
        client: GmailReader,
        parsers: list[EmailParser] | None = None,
        *,
        query: str,
        max_results: int = 20,
    ) -> None:
        self._client = client
        self._parsers = parsers if parsers is not None else default_email_parsers()
        self._query = query
        self._max_results = max_results

    def fetch_listings(self) -> list[PropertyListing]:
        listings: list[PropertyListing] = []
        for message_id in self._client.search_message_ids(
            self._query, max_results=self._max_results
        ):
            email = normalize_gmail_message(self._client.fetch_message(message_id))
            for parser in self._parsers:
                if parser.can_parse(email):
                    listings.extend(parser.parse(email))
                    break
        return listings
