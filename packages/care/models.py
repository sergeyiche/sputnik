"""Small dataclasses shared by the care store and service."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime


DEFAULT_INTRO = (
    "ИИ-помощник «Спутник» Благотворительного Фонда «Движение — Жизнь»"
)
DEFAULT_WELCOME = (
    "{intro}. Готово, теперь я на связи. Могу продолжить тему или ответить на вопрос. "
    "Я не врач и не заменяю консультацию. Если не хотите получать сообщения — напишите «стоп»."
)


@dataclass(frozen=True)
class CareSettings:
    tenant_id: int
    enabled: bool = False
    nudge_enabled: bool = True
    contact_ask_enabled: bool = True
    outreach_enabled: bool = False
    shadow_mode: bool = True
    timezone: str = "Europe/Moscow"
    quiet_start: str = "21:00"
    quiet_end: str = "10:00"
    nudge_delay_seconds: int = 180
    contact_ask_delay_seconds: int = 600
    max_nudges_per_session: int = 2
    contact_ask_cooldown_days: int = 7
    max_outreach_per_week: int = 2
    intro_text: str = DEFAULT_INTRO
    welcome_text: str = DEFAULT_WELCOME
    sms_enabled: bool = False
    sms_sender: str = ""
    sms_max_chars: int = 160
    channel_priority: tuple[str, ...] = ("max", "vk", "sms", "email")
    updated_at: str = ""


@dataclass
class CareProfile:
    id: int
    tenant_id: int
    status: str
    name: str
    role: str
    preferred_channel: str
    card_json: str
    card_version: int
    card_updated_at: str
    last_activity_at: str
    contact_asked_at: str
    paused_until: str
    created_at: str
    updated_at: str


@dataclass(frozen=True)
class CareContact:
    id: int
    profile_id: int
    tenant_id: int
    channel: str
    value: str
    normalized: str
    external_id: str = ""
    external_chat_id: str = ""
    status: str = "unverified"
    source: str = "widget"
    verified_at: str = ""
    created_at: str = ""
    updated_at: str = ""


@dataclass(frozen=True)
class CareConsent:
    id: int
    profile_id: int
    tenant_id: int
    scope: str
    channel: str
    granted: bool
    text_version: str
    source: str
    created_at: str
    revoked_at: str = ""


@dataclass(frozen=True)
class CareTask:
    id: int
    tenant_id: int
    profile_id: int | None
    session_id: str
    kind: str
    due_at: str
    status: str
    attempts: int
    max_attempts: int
    lease_until: str
    dedupe_key: str
    payload: dict
    last_error: str
    created_at: str
    updated_at: str


@dataclass
class CarePresence:
    session_id: str
    tenant_id: int | None
    widget_open: bool
    visible: bool
    last_seen_at: str
    last_typing_at: str = ""


@dataclass(frozen=True)
class CareMessage:
    id: int
    tenant_id: int
    profile_id: int | None
    thread_id: int | None
    session_id: str
    channel: str
    direction: str
    dialogue_message_id: int | None
    external_message_id: str
    kind: str
    status: str
    text: str
    error: str
    created_at: str
    account_id: int = 0


@dataclass(frozen=True)
class CareThread:
    id: int
    tenant_id: int
    profile_id: int
    channel: str
    external_id: str
    external_chat_id: str
    dialogue_session_id: str
    status: str
    processing_until: str
    last_inbound_at: str
    last_outbound_at: str
    created_at: str
    updated_at: str
    account_id: int = 0


@dataclass(frozen=True)
class ChannelAccount:
    """Transport-level channel: a MAX bot, a VK community or a mailbox."""

    id: int
    key: str
    provider: str
    tenant_id: int
    owner: str
    status: str
    mode: str
    display_name: str
    credentials_ref: str
    config: dict
    created_at: str
    updated_at: str


@dataclass(frozen=True)
class TenantChannel:
    """Activation and presentation of one channel account for its tenant."""

    id: int
    tenant_id: int
    account_id: int
    channel: str
    address: str
    enabled: bool
    presentation: dict
    created_at: str
    updated_at: str


@dataclass(frozen=True)
class CareDelivery:
    status: str
    kind: str
    external_message_id: str
    error: str
    care_message_id: int | None
    channel: str = ""
    direction: str = ""
    created_at: str = ""


def now_iso(value: datetime | None = None) -> str:
    from datetime import UTC

    return (value or datetime.now(UTC)).astimezone(UTC).isoformat()
