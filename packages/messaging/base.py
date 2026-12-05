"""Common transport contracts for care messages."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Mapping, Protocol


@dataclass(frozen=True)
class SendResult:
    ok: bool
    status: str
    external_message_id: str = ""
    error: str = ""

    @classmethod
    def sent(cls, external_message_id: str = "") -> "SendResult":
        return cls(ok=True, status="sent", external_message_id=external_message_id)

    @classmethod
    def mock(cls, external_message_id: str) -> "SendResult":
        return cls(ok=True, status="mock_sent", external_message_id=external_message_id)

    @classmethod
    def failed(cls, error: str) -> "SendResult":
        return cls(ok=False, status="failed", error=error[:500])


@dataclass(frozen=True)
class InboundUpdate:
    channel: str
    kind: str  # message|started|stopped|removed|muted
    external_id: str
    external_chat_id: str
    external_message_id: str
    text: str
    payload: str
    received_at: datetime
    raw: dict[str, Any] = field(default_factory=dict)


class ChannelAdapter(Protocol):
    channel: str

    def send_text(self, external_id: str, text: str, *, reply_to: str = "") -> SendResult: ...
