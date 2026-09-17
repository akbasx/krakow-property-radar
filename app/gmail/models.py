"""Google-independent normalized email model."""

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True, slots=True)
class NormalizedEmail:
    """Email fields made stable for future independent portal parsers."""

    message_id: str
    thread_id: str | None
    subject: str | None
    sender: str | None
    recipient: str | None
    sent_at: datetime | None
    text_body: str | None
    html_body: str | None
    snippet: str | None

