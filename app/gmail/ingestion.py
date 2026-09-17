"""Gmail search-to-parser ingestion without portal-specific assumptions."""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

from app.gmail.normalizer import normalize_gmail_message
from app.gmail.parsers import EmailParser, default_email_parsers
from app.models.property_listing import PropertyListing


class GmailReader(Protocol):
    """Read operations required by normalized email ingestion."""

    def search_message_ids(self, query: str, max_results: int = 20) -> list[str]: ...

    def fetch_message(self, message_id: str) -> dict[str, Any]: ...


@dataclass(frozen=True, slots=True)
class ParsedEmailResult:
    """Listings and isolated failures produced from one Gmail message."""

    message_id: str
    parser_name: str | None
    listings: list[PropertyListing]
    errors: list[str] = field(default_factory=list)
    observed_at: datetime | None = None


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
        return [
            listing
            for result in self.fetch_email_results()
            for listing in result.listings
        ]

    def fetch_email_results(self) -> list[ParsedEmailResult]:
        """Return per-message parser results while isolating individual failures."""

        results: list[ParsedEmailResult] = []
        for message_id in self._client.search_message_ids(
            self._query, max_results=self._max_results
        ):
            try:
                email = normalize_gmail_message(self._client.fetch_message(message_id))
            except Exception as error:
                results.append(
                    ParsedEmailResult(
                        message_id=message_id,
                        parser_name=None,
                        listings=[],
                        errors=[f"Message normalization failed ({type(error).__name__})."],
                    )
                )
                continue

            parser_errors: list[str] = []
            matched_parser: str | None = None
            parsed_listings: list[PropertyListing] = []
            for parser in self._parsers:
                parser_name = type(parser).__name__
                try:
                    if not parser.can_parse(email):
                        continue
                    matched_parser = parser_name
                    parsed_listings = parser.parse(email)
                    break
                except Exception as error:
                    parser_errors.append(
                        f"{parser_name} failed ({type(error).__name__})."
                    )
            results.append(
                ParsedEmailResult(
                    message_id=message_id,
                    parser_name=matched_parser,
                    listings=parsed_listings,
                    errors=parser_errors,
                    observed_at=email.sent_at,
                )
            )
        return results
