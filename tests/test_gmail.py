"""Offline tests for read-only Gmail OAuth, normalization, and ingestion."""

import base64
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from googleapiclient.errors import HttpError
from httplib2 import Response

import app.gmail.auth as auth_module
import app.gmail.inspect_message as inspect_module
from app.gmail import (
    DemoEmailParser,
    GmailAuthenticationError,
    GmailClient,
    GmailClientError,
    GmailEmailIngestionProvider,
    GmailMessageNotFoundError,
    GmailSettings,
    NormalizedEmail,
    authenticate_gmail,
    normalize_gmail_message,
)
from app.gmail.inspect_message import (
    GmailInspectionError,
    inspect_message,
    render_normalized_email,
)
from app.gmail.settings import GMAIL_READONLY_SCOPE
from app.models.property_listing import PropertyListing


def encode_body(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


def gmail_message(
    *,
    message_id: str = "message-1",
    subject: str | None = "Property alert",
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    headers = [
        {"name": "From", "value": "Alerts <alerts@example.test>"},
        {"name": "To", "value": "buyer@example.test"},
        {"name": "Date", "value": "Tue, 16 Sep 2026 10:30:00 +0200"},
    ]
    if subject is not None:
        headers.append({"name": "Subject", "value": subject})
    return {
        "id": message_id,
        "threadId": "thread-1",
        "snippet": "A listing alert",
        "internalDate": "1789547400000",
        "payload": payload
        or {
            "mimeType": "text/plain",
            "headers": headers,
            "body": {"data": encode_body("Plain alert body")},
        },
    }


def test_gmail_settings_use_safe_default_paths_and_readonly_scope() -> None:
    settings = GmailSettings()

    assert settings.credentials_path == Path("secrets/gmail_credentials.json")
    assert settings.token_path == Path("secrets/gmail_token.json")
    assert settings.scopes == (GMAIL_READONLY_SCOPE,)


def test_missing_credentials_has_clear_sanitized_error(tmp_path: Path) -> None:
    secret_text = "not-a-real-secret"
    settings = GmailSettings(
        credentials_path=tmp_path / "missing_credentials.json",
        token_path=tmp_path / secret_text / "token.json",
    )

    with pytest.raises(GmailAuthenticationError, match="credentials file is missing") as captured:
        authenticate_gmail(settings)

    assert secret_text not in str(captured.value)


@dataclass
class FakeCredentials:
    valid: bool
    expired: bool = False
    refresh_token: str | None = None
    refreshed: bool = False

    def refresh(self, request: object) -> None:
        self.refreshed = True
        self.valid = True

    def to_json(self) -> str:
        return '{"saved": true}'


def test_valid_saved_token_is_reused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    credentials_path = tmp_path / "credentials.json"
    token_path = tmp_path / "token.json"
    credentials_path.write_text("{}", encoding="utf-8")
    token_path.write_text("{}", encoding="utf-8")
    fake = FakeCredentials(valid=True)
    captured_scopes: list[str] = []

    def load_token(path: str, scopes: list[str]) -> FakeCredentials:
        assert path == str(token_path)
        captured_scopes.extend(scopes)
        return fake

    monkeypatch.setattr(
        auth_module.Credentials, "from_authorized_user_file", load_token
    )
    settings = GmailSettings(credentials_path=credentials_path, token_path=token_path)

    result = authenticate_gmail(settings)

    assert result is fake
    assert captured_scopes == [GMAIL_READONLY_SCOPE]


def test_expired_refreshable_token_is_refreshed_and_saved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    credentials_path = tmp_path / "credentials.json"
    token_path = tmp_path / "token.json"
    credentials_path.write_text("{}", encoding="utf-8")
    token_path.write_text("{}", encoding="utf-8")
    fake = FakeCredentials(valid=False, expired=True, refresh_token="fake-refresh")
    monkeypatch.setattr(
        auth_module.Credentials,
        "from_authorized_user_file",
        lambda *args, **kwargs: fake,
    )

    result = authenticate_gmail(
        GmailSettings(credentials_path=credentials_path, token_path=token_path)
    )

    assert result is fake
    assert fake.refreshed is True
    assert token_path.read_text(encoding="utf-8") == '{"saved": true}'


def test_missing_token_runs_installed_app_flow_and_saves_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    credentials_path = tmp_path / "credentials.json"
    token_path = tmp_path / "nested" / "token.json"
    credentials_path.write_text("{}", encoding="utf-8")
    fake = FakeCredentials(valid=True)
    captured: dict[str, object] = {}

    class FakeFlow:
        def run_local_server(self, *, port: int) -> FakeCredentials:
            captured["port"] = port
            return fake

    def create_flow(path: str, scopes: list[str]) -> FakeFlow:
        captured["path"] = path
        captured["scopes"] = scopes
        return FakeFlow()

    monkeypatch.setattr(
        auth_module.InstalledAppFlow, "from_client_secrets_file", create_flow
    )

    result = authenticate_gmail(
        GmailSettings(credentials_path=credentials_path, token_path=token_path)
    )

    assert result is fake
    assert captured == {
        "path": str(credentials_path),
        "scopes": [GMAIL_READONLY_SCOPE],
        "port": 0,
    }
    assert token_path.read_text(encoding="utf-8") == '{"saved": true}'


class FakeRequest:
    def __init__(self, response: Any = None, error: Exception | None = None) -> None:
        self.response = response
        self.error = error

    def execute(self) -> Any:
        if self.error is not None:
            raise self.error
        return self.response


class FakeMessagesResource:
    def __init__(self, list_response: Any, get_response: Any) -> None:
        self.list_response = list_response
        self.get_response = get_response
        self.list_arguments: dict[str, Any] | None = None
        self.get_arguments: dict[str, Any] | None = None

    def list(self, **kwargs: Any) -> FakeRequest:
        self.list_arguments = kwargs
        return FakeRequest(self.list_response)

    def get(self, **kwargs: Any) -> FakeRequest:
        self.get_arguments = kwargs
        return FakeRequest(self.get_response)


class FakeUsersResource:
    def __init__(self, messages: FakeMessagesResource) -> None:
        self._messages = messages

    def messages(self) -> FakeMessagesResource:
        return self._messages


class FakeGmailService:
    def __init__(self, messages: FakeMessagesResource) -> None:
        self._users = FakeUsersResource(messages)

    def users(self) -> FakeUsersResource:
        return self._users


def test_gmail_client_search_request_shape_and_fetch() -> None:
    raw_message = gmail_message()
    messages = FakeMessagesResource({"messages": [{"id": "a"}, {"id": "b"}]}, raw_message)
    client = GmailClient(FakeGmailService(messages))

    ids = client.search_message_ids("subject:alert newer_than:7d", max_results=7)
    fetched = client.fetch_message("a")

    assert ids == ["a", "b"]
    assert messages.list_arguments == {
        "userId": "me",
        "q": "subject:alert newer_than:7d",
        "maxResults": 7,
    }
    assert messages.get_arguments == {"userId": "me", "id": "a", "format": "full"}
    assert fetched == raw_message


def test_gmail_client_empty_results() -> None:
    client = GmailClient(FakeGmailService(FakeMessagesResource({}, {})))

    assert client.search_message_ids("label:inbox") == []


def test_gmail_client_failure_is_sanitized() -> None:
    secret = "secret-api-detail"

    class FailingService:
        def users(self) -> Any:
            raise RuntimeError(secret)

    with pytest.raises(GmailClientError) as captured:
        GmailClient(FailingService()).search_message_ids("newer_than:1d")

    assert secret not in str(captured.value)


def test_gmail_client_reports_message_not_found() -> None:
    class MissingMessagesResource(FakeMessagesResource):
        def get(self, **kwargs: Any) -> FakeRequest:
            error = HttpError(Response({"status": "404"}), b"not found")
            return FakeRequest(error=error)

    messages = MissingMessagesResource({}, {})

    with pytest.raises(GmailMessageNotFoundError, match="missing-id"):
        GmailClient(FakeGmailService(messages)).fetch_message("missing-id")


def test_normalizes_plain_text_headers_and_sender() -> None:
    email = normalize_gmail_message(gmail_message())

    assert email.message_id == "message-1"
    assert email.thread_id == "thread-1"
    assert email.subject == "Property alert"
    assert email.sender == "Alerts <alerts@example.test>"
    assert email.recipient == "buyer@example.test"
    assert email.sent_at == datetime(2026, 9, 16, 8, 30, tzinfo=UTC)
    assert email.text_body == "Plain alert body"
    assert email.html_body is None


def test_normalizes_html_only_and_missing_subject() -> None:
    payload = {
        "mimeType": "text/html",
        "headers": [{"name": "From", "value": "sender@example.test"}],
        "body": {"data": encode_body("<p>HTML alert</p>")},
    }

    email = normalize_gmail_message(gmail_message(subject=None, payload=payload))

    assert email.subject is None
    assert email.html_body == "<p>HTML alert</p>"
    assert email.text_body is None


def test_normalizes_multipart_alternative_and_nested_parts() -> None:
    payload = {
        "mimeType": "multipart/mixed",
        "headers": [],
        "body": {},
        "parts": [
            {
                "mimeType": "multipart/alternative",
                "body": {},
                "parts": [
                    {"mimeType": "text/plain", "body": {"data": encode_body("Text")}},
                    {"mimeType": "text/html", "body": {"data": encode_body("<b>HTML</b>")}},
                ],
            }
        ],
    }

    email = normalize_gmail_message(gmail_message(payload=payload))

    assert email.text_body == "Text"
    assert email.html_body == "<b>HTML</b>"


def test_base64url_padding_is_restored() -> None:
    text = "Kraków property alert"
    payload = {"mimeType": "text/plain", "headers": [], "body": {"data": encode_body(text)}}

    assert normalize_gmail_message(gmail_message(payload=payload)).text_body == text


def test_attachments_are_ignored_safely() -> None:
    payload = {
        "mimeType": "multipart/mixed",
        "headers": [],
        "body": {},
        "parts": [
            {
                "mimeType": "application/pdf",
                "filename": "listing.pdf",
                "body": {"attachmentId": "attachment-1"},
            },
            {"mimeType": "text/plain", "body": {"data": encode_body("Safe body")}},
        ],
    }

    email = normalize_gmail_message(gmail_message(payload=payload))

    assert email.text_body == "Safe body"
    assert email.html_body is None


def normalized_email(subject: str, message_id: str = "email-1") -> NormalizedEmail:
    return NormalizedEmail(
        message_id=message_id,
        thread_id="thread-1",
        subject=subject,
        sender="sender@example.test",
        recipient="buyer@example.test",
        sent_at=datetime(2026, 9, 16, tzinfo=UTC),
        text_body="Demo body",
        html_body=None,
        snippet="Demo",
    )


def test_demo_parser_recognizes_and_returns_normalized_listing() -> None:
    parser = DemoEmailParser()
    email = normalized_email("[PROPERTY-DEMO] Apartment")

    listings = parser.parse(email)

    assert parser.can_parse(email) is True
    assert len(listings) == 1
    assert isinstance(listings[0], PropertyListing)
    assert listings[0].source_listing_id == email.message_id
    assert parser.can_parse(normalized_email("Ordinary email")) is False


class FakeIngestionClient:
    def __init__(self, messages: list[dict[str, Any]]) -> None:
        self.messages = {message["id"]: message for message in messages}
        self.search_arguments: tuple[str, int] | None = None

    def search_message_ids(self, query: str, max_results: int = 20) -> list[str]:
        self.search_arguments = (query, max_results)
        return list(self.messages)

    def fetch_message(self, message_id: str) -> dict[str, Any]:
        return self.messages[message_id]


@dataclass
class MultipleListingParser:
    marker: str = "MULTI"

    def can_parse(self, email: NormalizedEmail) -> bool:
        return email.subject is not None and self.marker in email.subject

    def parse(self, email: NormalizedEmail) -> list[PropertyListing]:
        demo = DemoEmailParser().parse(
            NormalizedEmail(
                message_id=email.message_id,
                thread_id=email.thread_id,
                subject=f"[PROPERTY-DEMO] {email.subject}",
                sender=email.sender,
                recipient=email.recipient,
                sent_at=email.sent_at,
                text_body=email.text_body,
                html_body=email.html_body,
                snippet=email.snippet,
            )
        )[0]
        second_data = demo.model_dump(exclude={"price_per_m2_pln"})
        second_data["source_listing_id"] = f"{email.message_id}-2"
        return [demo, PropertyListing.model_validate(second_data)]


def test_ingestion_searches_normalizes_and_parses_multiple_listings() -> None:
    client = FakeIngestionClient([gmail_message(subject="MULTI alert")])
    provider = GmailEmailIngestionProvider(
        client,
        [MultipleListingParser()],
        query="subject:property",
        max_results=3,
    )

    listings = provider.fetch_listings()

    assert len(listings) == 2
    assert all(isinstance(listing, PropertyListing) for listing in listings)
    assert client.search_arguments == ("subject:property", 3)


def test_ingestion_skips_unmatched_email() -> None:
    client = FakeIngestionClient([gmail_message(subject="Unrelated")])
    provider = GmailEmailIngestionProvider(
        client,
        [DemoEmailParser()],
        query="label:inbox",
    )

    assert provider.fetch_listings() == []


def test_inspection_renders_all_normalized_fields_and_full_bodies() -> None:
    large_text = "text-section\n" * 1_000
    large_html = "<div>html-section</div>" * 1_000
    email = normalized_email("Diagnostic subject")
    email = NormalizedEmail(
        message_id=email.message_id,
        thread_id=email.thread_id,
        subject=email.subject,
        sender=email.sender,
        recipient=email.recipient,
        sent_at=email.sent_at,
        text_body=large_text,
        html_body=large_html,
        snippet=email.snippet,
    )

    output = render_normalized_email(email)

    assert "Message ID: email-1" in output
    assert "Thread ID: thread-1" in output
    assert "Sender: sender@example.test" in output
    assert "Recipient: buyer@example.test" in output
    assert "Subject: Diagnostic subject" in output
    assert "Date: 2026-09-16T00:00:00+00:00" in output
    assert "Snippet: Demo" in output
    assert large_text in output
    assert large_html in output


@pytest.mark.parametrize(
    ("text_body", "html_body"),
    [(None, "<p>HTML only</p>"), ("Text only", None), (None, None)],
)
def test_inspection_handles_missing_body_variants(
    text_body: str | None, html_body: str | None
) -> None:
    email = normalized_email("Body variants")
    rendered = render_normalized_email(
        NormalizedEmail(
            message_id=email.message_id,
            thread_id=None,
            subject=email.subject,
            sender=email.sender,
            recipient=email.recipient,
            sent_at=None,
            text_body=text_body,
            html_body=html_body,
            snippet=None,
        )
    )

    assert "Thread ID: Not available" in rendered
    assert "Date: Not available" in rendered
    assert "=== TEXT BODY ===" in rendered
    assert "=== HTML BODY ===" in rendered
    if text_body is not None:
        assert text_body in rendered
    if html_body is not None:
        assert html_body in rendered


def test_inspection_rejects_malformed_gmail_response() -> None:
    client = GmailClient(FakeGmailService(FakeMessagesResource({}, {"id": "broken"})))

    with pytest.raises(GmailInspectionError, match="malformed"):
        inspect_message(client, "broken")


def test_inspection_cli_uses_existing_layers_without_network(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    raw_message = gmail_message(subject="CLI diagnostic")
    service = FakeGmailService(FakeMessagesResource({}, raw_message))
    fake_credentials = object()
    monkeypatch.setattr(inspect_module, "authenticate_gmail", lambda: fake_credentials)
    monkeypatch.setattr(
        inspect_module,
        "build_gmail_service",
        lambda credentials: service if credentials is fake_credentials else None,
    )

    exit_code = inspect_module.main(["--message-id", "message-1"])
    output = capsys.readouterr().out

    assert exit_code == 0
    assert "Message ID: message-1" in output
    assert "Subject: CLI diagnostic" in output
    assert "Plain alert body" in output
