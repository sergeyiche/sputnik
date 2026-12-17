"""Care endpoints: widget polling/presence, MAX mock/live webhook, opt-out."""

from __future__ import annotations

import asyncio
import hmac
import logging
import re
import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Cookie, Depends, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse

from apps.api.app.channels import (
    account_callback_secret,
    account_confirmation,
    account_webhook_secret,
    max_adapter_for,
    vk_adapter_for,
)
from apps.api.app.config import settings
from apps.api.app.deps import (
    get_care_service,
    get_care_store,
    get_dialogue_store,
    get_mailer,
    get_platform_store,
    get_rag_pipeline,
    get_system_prompt_store,
)
from packages.care.models import DEFAULT_INTRO, ChannelAccount
from packages.messaging.base import SendResult
from packages.platform.phones import normalize_phone
from packages.platform.context import scope_var, tenant_var
from packages.platform.host import RequestScope
from packages.dialogue.store import DialogueStore
from packages.rag.trace import TurnTrace
from packages.rag.trace_cache import TraceCacheError
from packages.rag.trace_cache import enabled as trace_cache_enabled
from packages.rag.trace_cache import write as write_trace_cache
from packages.security.disclaimer import EMPTY_INPUT_ANSWER

from apps.api.app.api.routes.chat import (
    _direct_sources,
    _execute_action,
    _prepare_turn,
    _query_with_auth_retry,
    _trace_prepared,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/v1/care", tags=["care"])


_SESSION_ID = re.compile(r"^[A-Za-z0-9-]{8,64}$")
MAX_WELCOME = (
    "{intro}. Готово, теперь я на связи. Могу продолжить тему или ответить на вопрос. "
    "Я не врач и не заменяю консультацию. Если не хотите получать сообщения — ответьте «стоп»."
)
VK_WELCOME = (
    "{intro}. Готово, теперь я на связи. Могу продолжить тему или ответить на вопрос. "
    "Я не врач и не заменяю консультацию. Если не хотите получать сообщения — напишите «стоп»."
)


def _render_welcome(tenant_settings, channel: str) -> str:
    """Render the admin-edited welcome; ``{intro}`` is the only placeholder."""
    intro = tenant_settings.intro_text or DEFAULT_INTRO
    template = (tenant_settings.welcome_text or "").strip()
    if template:
        return template.replace("{intro}", intro)
    fallback = MAX_WELCOME if channel == "max" else VK_WELCOME
    return fallback.format(intro=intro)


def _tenant():
    scope = scope_var.get()
    if scope.kind == "legacy":
        return None
    if scope.kind != "tenant":
        raise HTTPException(status_code=404, detail="Ассистент доступен на поддомене организации")
    tenant = tenant_var.get()
    if tenant is None or tenant.status != "active":
        raise HTTPException(status_code=404, detail="Организация не найдена или ещё не включена")
    return tenant


def _clean_session_id(value: str | None) -> str | None:
    if not value:
        return None
    text = value.strip()
    return text if _SESSION_ID.fullmatch(text) else None


def _session_id(request: Request, cookie: str | None) -> str | None:
    return _clean_session_id(request.headers.get("x-session-id") or cookie)


def _account_enabled(care, account: ChannelAccount) -> bool:
    channel = care.get_tenant_channel(account.id)
    return channel is not None and channel.enabled


def _require_account(care, account_key: str, provider: str) -> ChannelAccount:
    account = care.get_account_by_key(account_key)
    if (
        account is None
        or account.provider != provider
        or account.status != "active"
        or not _account_enabled(care, account)
    ):
        raise HTTPException(status_code=404, detail="Канал не найден или не включён")
    return account


def _sole_active_account(care, provider: str) -> ChannelAccount:
    """Compatibility route: only for deployments with exactly one account."""
    accounts = [
        account
        for account in care.list_accounts(provider=provider, active_only=True)
        if _account_enabled(care, account)
    ]
    if len(accounts) != 1:
        raise HTTPException(
            status_code=404,
            detail="Укажите account_key: /webhooks/{account_key}/" + provider,
        )
    return accounts[0]


def _thread_for(account: ChannelAccount, care, channel: str, external_id: str):
    thread = care.thread_by_external(
        tenant_id=account.tenant_id,
        channel=channel,
        external_id=external_id,
        account_id=account.id,
    )
    if thread is not None:
        return thread
    # Migration safety: adopt a pre-registry thread of the same tenant.  The
    # unique key is still (tenant, channel, external_id), so there can be only
    # one such row; after adoption the account filter works as usual.
    legacy = care.thread_by_external(
        tenant_id=account.tenant_id,
        channel=channel,
        external_id=external_id,
        account_id=None,
    )
    if legacy is None or legacy.account_id != 0:
        return None
    care.upsert_thread(
        tenant_id=legacy.tenant_id,
        profile_id=legacy.profile_id,
        channel=legacy.channel,
        external_id=legacy.external_id,
        external_chat_id=legacy.external_chat_id,
        dialogue_session_id=legacy.dialogue_session_id,
        status=legacy.status,
        account_id=account.id,
    )
    return care.thread_by_external(
        tenant_id=account.tenant_id,
        channel=channel,
        external_id=external_id,
        account_id=account.id,
    )


def _account_for_thread(thread, care, provider: str) -> ChannelAccount:
    if thread.account_id:
        account = care.get_account(thread.account_id)
        if account is not None and account.status == "active":
            return account
    account = care.account_for_tenant(thread.tenant_id, provider)
    if account is None:
        raise HTTPException(status_code=409, detail=f"Канал {provider} не настроен для организации")
    return account


def _vk_user_profile(adapter, user_id: str) -> dict[str, str]:
    try:
        return adapter.get_user_profile(user_id)
    except Exception:  # noqa: BLE001 - profile enrichment must not block a reply
        logger.warning("VK profile lookup failed for user %s", user_id)
        return {}


def _apply_vk_identity(
    *,
    care,
    tenant_id: int,
    profile_id: int,
    user_id: str,
    peer_id: str,
    identity: dict[str, str],
) -> None:
    """Fill name / VK link / optional phone from the VK public profile."""
    care.ensure_profile_name(profile_id, tenant_id=tenant_id, name=identity.get("name", ""))
    screen = (identity.get("screen_name") or "").strip().lstrip("@")
    link = f"@{screen}" if screen else f"vk.com/id{user_id}"
    normalized = screen.lower() if screen else f"id{user_id}"
    care.bind_contact(
        profile_id,
        tenant_id=tenant_id,
        channel="vk",
        external_id=user_id,
        external_chat_id=peer_id,
        value=link,
        normalized=normalized,
    )
    raw_phone = (identity.get("phone") or "").strip()
    if raw_phone:
        try:
            phone = normalize_phone(raw_phone)
        except ValueError:
            phone = ""
        if phone:
            care.upsert_contact(
                profile_id,
                tenant_id=tenant_id,
                channel="phone",
                value=phone,
                normalized=phone,
                source="vk_profile",
                status="unverified",
            )


def _require_dev() -> None:
    if not settings.care_dev_mode:
        raise HTTPException(status_code=404, detail="Not found")


def _send_vk_welcome(
    *,
    account: ChannelAccount,
    tenant_id: int,
    profile_id: int,
    session_id: str,
    user_id: str,
    peer_id: str,
    thread_id: int,
    dialogue: DialogueStore,
    care,
) -> dict:
    profile = care.get_profile(profile_id, tenant_id=tenant_id)
    if profile is None:
        raise HTTPException(status_code=404, detail="Профиль не найден")
    care.link_session(profile.id, session_id, tenant_id=tenant_id, linked_by="vk")
    care.bind_contact(
        profile.id,
        tenant_id=tenant_id,
        channel="vk",
        external_id=user_id,
        external_chat_id=peer_id,
    )
    # Writing first is consent to replies, but not yet to proactive care.
    # Proactive consent is recorded by message_allow or the widget 10-minute prompt.
    tenant_settings = care.settings_for(tenant_id)
    text = _render_welcome(tenant_settings, "vk")
    message_id = dialogue.record_assistant_message(
        session_id,
        tenant_id=tenant_id,
        text=text,
        channel="vk",
        topic=profile.name or None,
    )
    if tenant_settings.shadow_mode:
        send = SendResult(ok=True, status="shadow")
    else:
        send = vk_adapter_for(account).send_text(peer_id, text)
    care.record_message(
        tenant_id=tenant_id,
        profile_id=profile.id,
        thread_id=thread_id,
        session_id=session_id,
        channel="vk",
        direction="outbound",
        text=text,
        kind="system",
        status=send.status,
        dialogue_message_id=message_id,
        external_message_id=send.external_message_id,
        error=send.error,
        account_id=account.id,
    )
    care.event(
        tenant_id=tenant_id,
        kind="vk_bound",
        profile_id=profile.id,
        session_id=session_id,
        payload={"thread_id": thread_id, "status": send.status},
    )
    return {"ok": send.ok, "session_id": session_id, "profile_id": profile.id, "thread_id": thread_id}


def _start_vk_for_account(
    *,
    account: ChannelAccount,
    user_id: str,
    peer_id: str,
    dialogue: DialogueStore,
    care,
    user_name: str = "",
) -> dict | None:
    tenant = get_platform_store().get_by_id(account.tenant_id)
    if tenant is None or tenant.status != "active":
        logger.warning("VK account %s points to a missing or inactive tenant", account.key)
        return None
    if not care.settings_for(tenant.id).enabled:
        logger.info("VK start for tenant %s, care is disabled", tenant.slug)
        return None
    existing = _thread_for(account, care, "vk", user_id)
    if existing is not None:
        care.ensure_profile_name(existing.profile_id, tenant_id=tenant.id, name=user_name)
        return _send_vk_welcome(
            account=account,
            tenant_id=tenant.id,
            profile_id=existing.profile_id,
            session_id=existing.dialogue_session_id,
            user_id=user_id,
            peer_id=peer_id,
            thread_id=existing.id,
            dialogue=dialogue,
            care=care,
        )
    profile = care.create_profile(tenant.id, name=user_name)
    session_id = f"vk-{tenant.id}-{user_id}"
    care.link_session(profile.id, session_id, tenant_id=tenant.id, linked_by="vk")
    thread = care.upsert_thread(
        tenant_id=tenant.id,
        profile_id=profile.id,
        channel="vk",
        external_id=user_id,
        external_chat_id=peer_id,
        dialogue_session_id=session_id,
        account_id=account.id,
    )
    return _send_vk_welcome(
        account=account,
        tenant_id=tenant.id,
        profile_id=profile.id,
        session_id=session_id,
        user_id=user_id,
        peer_id=peer_id,
        thread_id=thread.id,
        dialogue=dialogue,
        care=care,
    )


def _bind_vk(
    *,
    token: str,
    user_id: str,
    peer_id: str,
    dialogue: DialogueStore,
    care,
    account: ChannelAccount,
    user_name: str = "",
) -> dict:
    if not token:
        raise HTTPException(status_code=400, detail="Нет токена привязки VK")
    row = care.consume_link_token(token, channel="vk")
    if row is None:
        raise HTTPException(status_code=400, detail="Ссылка VK устарела или уже использована")
    tenant_id = int(row["tenant_id"])
    token_account_id = int(row.get("account_id") or 0)
    if tenant_id != account.tenant_id or (token_account_id and token_account_id != account.id):
        raise HTTPException(status_code=404, detail="Ссылка привязки относится к другому каналу")
    profile = care.get_profile(int(row["profile_id"]), tenant_id=tenant_id)
    if profile is None:
        raise HTTPException(status_code=404, detail="Профиль не найден")
    care.ensure_profile_name(profile.id, tenant_id=tenant_id, name=user_name)
    if not care.settings_for(tenant_id).enabled:
        raise HTTPException(status_code=409, detail="Забота выключена для организации")
    session_id = row["session_id"] or f"vk-{tenant_id}-{user_id}"
    thread = care.upsert_thread(
        tenant_id=tenant_id,
        profile_id=profile.id,
        channel="vk",
        external_id=user_id,
        external_chat_id=peer_id,
        dialogue_session_id=session_id,
        account_id=account.id,
    )
    return _send_vk_welcome(
        account=account,
        tenant_id=tenant_id,
        profile_id=profile.id,
        session_id=session_id,
        user_id=user_id,
        peer_id=peer_id,
        thread_id=thread.id,
        dialogue=dialogue,
        care=care,
    )


def _answer_vk(thread, user_text: str, dialogue: DialogueStore, care, account: ChannelAccount | None = None) -> int | None:
    account = account or _account_for_thread(thread, care, "vk")
    return _answer_thread(
        thread, user_text, dialogue, care, channel="vk", adapter=vk_adapter_for(account), account=account
    )


def _send_welcome(
    *,
    account: ChannelAccount,
    tenant_id: int,
    profile_id: int,
    session_id: str,
    user_id: str,
    chat_id: str,
    thread_id: int,
    dialogue: DialogueStore,
    care,
) -> dict:
    profile = care.get_profile(profile_id, tenant_id=tenant_id)
    if profile is None:
        raise HTTPException(status_code=404, detail="Профиль не найден")
    care.link_session(profile.id, session_id, tenant_id=tenant_id, linked_by="max")
    care.bind_contact(
        profile.id,
        tenant_id=tenant_id,
        channel="max",
        external_id=user_id,
        external_chat_id=chat_id,
    )
    tenant_settings = care.settings_for(tenant_id)
    text = _render_welcome(tenant_settings, "max")
    message_id = dialogue.record_assistant_message(
        session_id,
        tenant_id=tenant_id,
        text=text,
        channel="max",
        topic=profile.name or None,
    )
    if tenant_settings.shadow_mode:
        send = SendResult(ok=True, status="shadow")
    else:
        send = max_adapter_for(account).send_text(user_id, text)
    care.record_message(
        tenant_id=tenant_id,
        profile_id=profile.id,
        thread_id=thread_id,
        session_id=session_id,
        channel="max",
        direction="outbound",
        text=text,
        kind="system",
        status=send.status,
        dialogue_message_id=message_id,
        external_message_id=send.external_message_id,
        error=send.error,
        account_id=account.id,
    )
    care.event(
        tenant_id=tenant_id,
        kind="max_bound",
        profile_id=profile.id,
        session_id=session_id,
        payload={"thread_id": thread_id, "status": send.status},
    )
    return {"ok": send.ok, "session_id": session_id, "profile_id": profile.id, "thread_id": thread_id}


def _start_max_for_account(
    *,
    account: ChannelAccount,
    user_id: str,
    chat_id: str,
    dialogue: DialogueStore,
    care,
    user_name: str = "",
) -> dict | None:
    """A user opened this tenant's dedicated bot directly (no deep-link token)."""
    tenant = get_platform_store().get_by_id(account.tenant_id)
    if tenant is None or tenant.status != "active":
        logger.warning("MAX account %s points to a missing or inactive tenant", account.key)
        return None
    if not care.settings_for(tenant.id).enabled:
        logger.info("MAX bot started for tenant %s, care is disabled", tenant.slug)
        return None
    external_id = user_id or chat_id
    existing = _thread_for(account, care, "max", external_id)
    if existing is not None:
        care.ensure_profile_name(existing.profile_id, tenant_id=tenant.id, name=user_name)
        return _send_welcome(
            account=account,
            tenant_id=tenant.id,
            profile_id=existing.profile_id,
            session_id=existing.dialogue_session_id,
            user_id=user_id or chat_id,
            chat_id=chat_id or user_id,
            thread_id=existing.id,
            dialogue=dialogue,
            care=care,
        )
    profile = care.create_profile(tenant.id, name=user_name)
    session_id = f"max-{tenant.id}-{external_id}"
    care.link_session(profile.id, session_id, tenant_id=tenant.id, linked_by="max")
    thread = care.upsert_thread(
        tenant_id=tenant.id,
        profile_id=profile.id,
        channel="max",
        external_id=external_id,
        external_chat_id=chat_id or user_id,
        dialogue_session_id=session_id,
        account_id=account.id,
    )
    return _send_welcome(
        account=account,
        tenant_id=tenant.id,
        profile_id=profile.id,
        session_id=session_id,
        user_id=user_id or chat_id,
        chat_id=chat_id or user_id,
        thread_id=thread.id,
        dialogue=dialogue,
        care=care,
    )


def _bind_started(
    *,
    token: str,
    user_id: str,
    chat_id: str,
    dialogue: DialogueStore,
    care,
    account: ChannelAccount,
    user_name: str = "",
    token_row: dict | None = None,
) -> dict:
    if not token and token_row is None:
        raise HTTPException(status_code=400, detail="Нет токена привязки")
    row = token_row if token_row is not None else care.consume_link_token(token, channel="max")
    if row is None:
        raise HTTPException(status_code=400, detail="Ссылка устарела или уже использована")
    tenant_id = int(row["tenant_id"])
    token_account_id = int(row.get("account_id") or 0)
    if tenant_id != account.tenant_id or (token_account_id and token_account_id != account.id):
        raise HTTPException(status_code=404, detail="Ссылка привязки относится к другому каналу")
    profile_id = int(row["profile_id"])
    session_id = row["session_id"] or f"max-{tenant_id}-{user_id or chat_id}"
    profile = care.get_profile(profile_id, tenant_id=tenant_id)
    if profile is None:
        raise HTTPException(status_code=404, detail="Профиль не найден")
    care.ensure_profile_name(profile.id, tenant_id=tenant_id, name=user_name)
    if not care.settings_for(tenant_id).enabled:
        raise HTTPException(status_code=409, detail="Забота выключена для организации")
    thread = care.upsert_thread(
        tenant_id=tenant_id,
        profile_id=profile.id,
        channel="max",
        external_id=user_id or chat_id,
        external_chat_id=chat_id or user_id,
        dialogue_session_id=session_id,
        account_id=account.id,
    )
    return _send_welcome(
        account=account,
        tenant_id=tenant_id,
        profile_id=profile.id,
        session_id=session_id,
        user_id=user_id or chat_id,
        chat_id=chat_id or user_id,
        thread_id=thread.id,
        dialogue=dialogue,
        care=care,
    )


@router.get("/poll")
def poll(
    request: Request,
    after_id: int = Query(default=0, ge=0),
    cookie_session: str | None = Cookie(default=None, alias=settings.session_cookie_name),
    dialogue: DialogueStore = Depends(get_dialogue_store),
    care=Depends(get_care_store),
    service=Depends(get_care_service),
) -> dict:
    tenant = _tenant()
    tenant_id = None if tenant is None else tenant.id
    session_id = _session_id(request, cookie_session)
    if tenant_id is None or not session_id:
        return {"messages": [], "last_message_id": 0, "server_time": datetime.now(UTC).isoformat()}
    found = dialogue.get(session_id, tenant_id=tenant_id)
    if found is None:
        return {"messages": [], "last_message_id": 0, "server_time": datetime.now(UTC).isoformat()}
    service.on_presence(session_id, tenant_id=tenant_id, widget_open=True, visible=True)
    delivery = care.delivery_for_session(session_id, tenant_id=tenant_id)
    items = []
    for item in found.messages:
        if item.channel != "widget" or item.id <= after_id:
            continue
        info = delivery.get(item.id)
        items.append(
            {
                "id": item.id,
                "role": item.role,
                "content": item.content,
                "sources": item.sources,
                "created_at": item.created_at,
                "channel": item.channel,
                "care_kind": info.kind if info else "",
                "delivery_status": info.status if info else ("delivered" if item.role == "assistant" else "received"),
            }
        )
    page = items[-50:]
    return {
        "messages": page,
        "last_message_id": max((item["id"] for item in page), default=after_id),
        "server_time": datetime.now(UTC).isoformat(),
    }


@router.post("/presence")
def presence(
    request: Request,
    body: dict,
    cookie_session: str | None = Cookie(default=None, alias=settings.session_cookie_name),
    service=Depends(get_care_service),
) -> dict:
    tenant = _tenant()
    session_id = _session_id(request, cookie_session)
    if not session_id:
        raise HTTPException(status_code=400, detail="Нет session id")
    service.on_presence(
        session_id,
        tenant_id=None if tenant is None else tenant.id,
        widget_open=bool(body.get("open", True)),
        visible=bool(body.get("visible", True)),
        typing=bool(body.get("typing", False)),
    )
    return {"ok": True}


@router.post("/optout")
def optout(
    request: Request,
    body: dict | None = None,
    cookie_session: str | None = Cookie(default=None, alias=settings.session_cookie_name),
    dialogue: DialogueStore = Depends(get_dialogue_store),
    care=Depends(get_care_store),
) -> dict:
    tenant = _tenant()
    session_id = _session_id(request, cookie_session)
    if tenant is None or not session_id:
        return {"ok": True}
    profile = care.profile_for_session(session_id, tenant_id=tenant.id)
    if profile is None:
        profile = care.create_profile(tenant.id)
        care.link_session(profile.id, session_id, tenant_id=tenant.id, linked_by="optout")
    channel = str((body or {}).get("channel") or "max")
    care.add_consent(
        profile.id,
        tenant_id=tenant.id,
        scope="care_messaging",
        channel=channel,
        granted=False,
        text_version="care-v1",
        source="widget_optout",
    )
    care.pause_profile(profile.id, tenant_id=tenant.id)
    care.event(tenant_id=tenant.id, kind="opt_out", profile_id=profile.id, session_id=session_id, payload={"channel": channel})
    return {"ok": True}


@router.post("/mock/bot_started")
def mock_bot_started(
    body: dict,
    dialogue: DialogueStore = Depends(get_dialogue_store),
    care=Depends(get_care_store),
) -> dict:
    _require_dev()
    token = str(body.get("token") or "")
    chat_id = str(body.get("chat_id") or body.get("user_id") or "")
    user_id = str(body.get("user_id") or chat_id)
    if not chat_id:
        raise HTTPException(status_code=400, detail="Нет chat_id")
    row = care.consume_link_token(token, channel="max")
    if row is None:
        raise HTTPException(status_code=400, detail="Ссылка устарела или уже использована")
    tenant_id = int(row["tenant_id"])
    account = care.account_for_tenant(tenant_id, "max")
    if account is None:
        raise HTTPException(status_code=409, detail="Канал MAX не настроен для организации")
    return _bind_started(
        token=token,
        user_id=user_id,
        chat_id=chat_id,
        dialogue=dialogue,
        care=care,
        account=account,
        token_row=row,
    )


@router.post("/mock/message")
def mock_message(
    body: dict,
    dialogue: DialogueStore = Depends(get_dialogue_store),
    care=Depends(get_care_store),
    tenant_id: int | None = None,
) -> dict:
    _require_dev()
    text = str(body.get("text") or "").strip()
    chat_id = str(body.get("chat_id") or body.get("user_id") or "")
    user_id = str(body.get("user_id") or chat_id)
    if not text or not chat_id:
        raise HTTPException(status_code=400, detail="Нужны chat_id и text")
    if tenant_id is None:
        tenant = _tenant()
        tenant_id = None if tenant is None else tenant.id
    if tenant_id is None:
        raise HTTPException(status_code=400, detail="Не удалось определить организацию")
    account = care.account_for_tenant(tenant_id, "max")
    if account is None:
        raise HTTPException(status_code=409, detail="Канал MAX не настроен для организации")
    thread = _thread_for(account, care, "max", user_id)
    if thread is None:
        thread = _thread_for(account, care, "max", chat_id)
    if thread is None:
        raise HTTPException(status_code=404, detail="MAX-тред не найден; сначала привяжите чат")
    user_message_id = dialogue.record_user_message(
        thread.dialogue_session_id,
        tenant_id=thread.tenant_id,
        text=text,
        channel="max",
        topic=text[:200],
    )
    care.record_message(
        tenant_id=thread.tenant_id,
        profile_id=thread.profile_id,
        thread_id=thread.id,
        session_id=thread.dialogue_session_id,
        channel="max",
        direction="inbound",
        text=text,
        kind="dialog",
        status="received",
        dialogue_message_id=user_message_id,
        external_message_id=f"mock-in-{uuid.uuid4().hex[:12]}",
        account_id=account.id,
    )
    answer = "Получил сообщение. Это тестовый ответ MAX в mock-режиме."
    answer_id = dialogue.record_assistant_message(
        thread.dialogue_session_id,
        tenant_id=thread.tenant_id,
        text=answer,
        channel="max",
    )
    send = max_adapter_for(account).send_text(user_id, answer)
    care.record_message(
        tenant_id=thread.tenant_id,
        profile_id=thread.profile_id,
        thread_id=thread.id,
        session_id=thread.dialogue_session_id,
        channel="max",
        direction="outbound",
        text=answer,
        kind="dialog",
        status=send.status,
        dialogue_message_id=answer_id,
        external_message_id=send.external_message_id,
        error=send.error,
        account_id=account.id,
    )
    return {"ok": True, "session_id": thread.dialogue_session_id, "message_id": answer_id}


def _with_answer_suffix(answer: str, suffix: str) -> str:
    suffix = (suffix or "").strip()
    if not suffix:
        return answer
    return f"{(answer or '').rstrip()}\n\n{suffix}".strip()


def _thread_history(dialogue: DialogueStore, thread, tenant_id: int) -> tuple[list[dict[str, str]], str]:
    loaded = dialogue.get(thread.dialogue_session_id, tenant_id=tenant_id)
    if loaded is None:
        return [], ""
    items = loaded.messages
    if items and items[-1].role == "user":
        items = items[:-1]
    history = [
        {"role": item.role, "content": item.content}
        for item in items[-8:]
        if item.channel in {"widget", "max", "vk", "email"} and item.role in {"user", "assistant"}
    ]
    return history, loaded.topic


def _source_link_suffix(sources: list[dict] | None, tenant, channel: str) -> str:
    """Plain-text links for channels that have no source-card UI."""
    if channel == "widget" or not sources:
        return ""
    lines: list[str] = []
    seen: set[str] = set()
    for item in sources:
        url = str(item.get("url") or "").strip()
        if not url:
            continue
        if url.startswith("/"):
            url = f"https://{tenant.slug}.{settings.platform_base_domain}{url}"
        if not url.startswith(("http://", "https://")) or url in seen:
            continue
        seen.add(url)
        title = str(item.get("title") or item.get("source") or "Материал").strip()
        lines.append(f"{len(lines) + 1}. {title} — {url}")
        if len(lines) >= 3:
            break
    if not lines:
        return ""
    return "Материалы по теме:\n" + "\n".join(lines)


def _deliver_thread_answer(
    thread,
    answer: str,
    *,
    sources: list[dict] | None,
    trace: TurnTrace | None,
    dialogue: DialogueStore,
    care,
    channel: str,
    adapter,
    account_id: int,
    settings_for_tenant,
    email_context: dict | None = None,
) -> int | None:
    final = (answer or "").strip()[:4000]
    answer_id = dialogue.record_assistant_message(
        thread.dialogue_session_id,
        tenant_id=thread.tenant_id,
        text=final,
        channel=channel,
        sources=sources or [],
    )
    if trace_cache_enabled() and answer_id and trace is not None:
        trace.session.update(
            {
                "id": thread.dialogue_session_id,
                "message_id": int(answer_id),
                "channel": channel,
                "created_at": trace.session.get("created_at") or trace.created_at,
            }
        )
        if not trace.result:
            trace.set_result(status="ok", answer=final, llm_called=False, sources=sources or [])
        else:
            trace.result["answer"] = final
            trace.result["sources"] = sources or []
        try:
            write_trace_cache(trace.to_dict())
        except TraceCacheError as exc:
            logger.warning("%s trace cache write failed: %s", channel, exc)
        except Exception:
            logger.exception("%s trace cache write failed", channel)
    if settings_for_tenant.shadow_mode:
        care.record_message(
            tenant_id=thread.tenant_id,
            profile_id=thread.profile_id,
            thread_id=thread.id,
            session_id=thread.dialogue_session_id,
            channel=channel,
            direction="outbound",
            text=final,
            kind="dialog",
            status="shadow",
            dialogue_message_id=answer_id,
            account_id=account_id,
        )
        return answer_id
    # MAX sends to user_id; VK sends to peer_id. Do not use MAX chat_id here.
    target = thread.external_id if channel == "max" else (thread.external_chat_id or thread.external_id)
    if channel == "email":
        context = email_context or {}
        send = adapter.send_text(
            target,
            final,
            subject=context.get("subject", ""),
            in_reply_to=context.get("in_reply_to", ""),
            references=context.get("references", ""),
        )
    else:
        send = adapter.send_text(target, final)
    care.record_message(
        tenant_id=thread.tenant_id,
        profile_id=thread.profile_id,
        thread_id=thread.id,
        session_id=thread.dialogue_session_id,
        channel=channel,
        direction="outbound",
        text=final,
        kind="dialog",
        status=send.status,
        dialogue_message_id=answer_id,
        external_message_id=send.external_message_id,
        error=send.error,
        account_id=account_id,
    )
    care.event(
        tenant_id=thread.tenant_id,
        kind=f"{channel}_answer_sent",
        profile_id=thread.profile_id,
        session_id=thread.dialogue_session_id,
        payload={"thread_id": thread.id, "status": send.status},
    )
    return answer_id


def _answer_thread(
    thread,
    user_text: str,
    dialogue: DialogueStore,
    care,
    *,
    channel: str,
    adapter,
    account: ChannelAccount | None = None,
    email_context: dict | None = None,
    prefix: str = "",
) -> int | None:
    """Answer a messenger/email turn through the same skill+RAG path as the widget."""
    account_id = account.id if account is not None else thread.account_id
    tenant = get_platform_store().get_by_id(thread.tenant_id)
    if tenant is None or tenant.status != "active":
        return None
    settings_for_tenant = care.settings_for(thread.tenant_id)
    if not settings_for_tenant.enabled:
        logger.info("%s answer skipped: care disabled for tenant %s", channel, tenant.slug)
        return None
    scope_token = scope_var.set(
        RequestScope(kind="tenant", host=f"{tenant.slug}.{settings.platform_base_domain}", slug=tenant.slug)
    )
    tenant_token = tenant_var.set(tenant)
    trace = TurnTrace.start(
        tenant=tenant,
        session_id=thread.dialogue_session_id,
        question=user_text,
        stream=False,
        channel=channel,
    )
    try:
        if not (user_text or "").strip():
            trace.routing.update(
                {
                    "branch": "empty_input",
                    "continuation": False,
                    "search_query": "",
                    "skills": [],
                    "skill_effects": {
                        "search_query_changed": False,
                        "boost_sources": [],
                        "system_prompt_changed": False,
                        "suggestions": [],
                    },
                    "exact_lookup": False,
                }
            )
            trace.set_result(
                status="direct",
                answer=EMPTY_INPUT_ANSWER,
                llm_called=False,
                reason="empty_input",
                sources=[],
            )
            return _deliver_thread_answer(
                thread,
                EMPTY_INPUT_ANSWER,
                sources=[],
                trace=trace,
                dialogue=dialogue,
                care=care,
                channel=channel,
                adapter=adapter,
                account_id=account_id,
                settings_for_tenant=settings_for_tenant,
                email_context=email_context,
            )

        rag = None
        rag_error: Exception | None = None
        try:
            rag = get_rag_pipeline()
        except Exception as exc:  # noqa: BLE001
            rag_error = exc

        if rag is None:
            answer = "Извините, не получилось обработать вопрос. Попробуйте, пожалуйста, ещё раз."
            trace.set_result(
                status="fallback",
                answer=answer,
                llm_called=False,
                reason="rag_unavailable",
                error=type(rag_error).__name__ if rag_error else "RAGUnavailable",
            )
            return _deliver_thread_answer(
                thread,
                answer,
                sources=[],
                trace=trace,
                dialogue=dialogue,
                care=care,
                channel=channel,
                adapter=adapter,
                account_id=account_id,
                settings_for_tenant=settings_for_tenant,
                email_context=email_context,
            )

        history, topic = _thread_history(dialogue, thread, thread.tenant_id)
        try:
            prepared = _prepare_turn(
                rag,
                dialogue,
                thread.tenant_id,
                thread.dialogue_session_id,
                user_text,
                trace=trace,
                history=history,
                session_id=thread.dialogue_session_id,
                topic=topic,
                store=get_platform_store(),
            )
        except Exception as exc:  # noqa: BLE001 - preparation failure must not break delivery
            logger.exception("%s turn preparation failed for thread %s", channel, thread.id)
            answer = "Извините, не получилось подготовить ответ. Попробуйте, пожалуйста, ещё раз."
            trace.set_result(
                status="fallback",
                answer=answer,
                llm_called=False,
                reason="preparation_failure",
                error=type(exc).__name__,
            )
            return _deliver_thread_answer(
                thread,
                answer,
                sources=[],
                trace=trace,
                dialogue=dialogue,
                care=care,
                channel=channel,
                adapter=adapter,
                account_id=account_id,
                settings_for_tenant=settings_for_tenant,
                email_context=email_context,
            )

        if prepared.action is not None:
            try:
                mailer = get_mailer()
            except Exception:  # noqa: BLE001 - tool handles missing mailer
                mailer = None
            prepared = _execute_action(
                prepared,
                rag=rag,
                dialogue=dialogue,
                tenant=tenant,
                tenant_id=thread.tenant_id,
                mailer=mailer,
                question=user_text,
                care_service=get_care_service(),
            )
            _trace_prepared(
                trace,
                prepared,
                branch="workflow",
                continuation=bool(prepared.prompt_meaning),
                question=user_text,
            )

        if prepared.clarification or prepared.direct_answer:
            answer = prepared.direct_answer or prepared.clarification or ""
            answer = _with_answer_suffix(answer, prepared.answer_suffix)
            sources = _direct_sources(tenant, prepared) if prepared.direct_answer else []
            source_suffix = _source_link_suffix(sources, tenant, channel)
            if source_suffix:
                answer = f"{answer.rstrip()}\n\n{source_suffix}"
            if prefix:
                answer = f"{prefix}\n\n{answer}".strip()
            reason = "clarification" if prepared.clarification else str(
                trace.routing.get("branch") or "direct"
            )
            trace.set_result(
                status="direct",
                answer=answer,
                llm_called=False,
                reason=reason,
                sources=sources,
            )
            return _deliver_thread_answer(
                thread,
                answer,
                sources=sources,
                trace=trace,
                dialogue=dialogue,
                care=care,
                channel=channel,
                adapter=adapter,
                account_id=account_id,
                settings_for_tenant=settings_for_tenant,
                email_context=email_context,
            )

        skill = prepared.skill_turn
        try:
            result = _query_with_auth_retry(
                rag,
                user_text,
                prepared.history,
                search_query=(skill.search_query if skill else prepared.search_query),
                topic=prepared.prompt_topic,
                meaning=prepared.prompt_meaning,
                system_prompt=(skill.system_prompt if skill else None),
                boost_sources=(skill.boost_sources if skill else None),
                boost_limit=(skill.boost_limit if skill else 1),
                extra_chunks=list(prepared.extra_chunks),
                skills=(skill.payload() if skill else []),
                trace=trace,
            )
        except Exception as exc:  # noqa: BLE001 - keep channel delivery alive
            logger.exception("%s RAG answer failed for thread %s", channel, thread.id)
            answer = "Извините, не получилось обработать вопрос. Попробуйте, пожалуйста, ещё раз."
            trace.set_result(
                status="fallback",
                answer=answer,
                llm_called=True,
                reason="llm_failure",
                error=type(exc).__name__,
            )
            return _deliver_thread_answer(
                thread,
                answer,
                sources=[],
                trace=trace,
                dialogue=dialogue,
                care=care,
                channel=channel,
                adapter=adapter,
                account_id=account_id,
                settings_for_tenant=settings_for_tenant,
                email_context=email_context,
            )

        answer = _with_answer_suffix(result.answer, prepared.answer_suffix)
        suffix = _source_link_suffix(result.sources, tenant, channel)
        if suffix:
            answer = f"{answer.rstrip()}\n\n{suffix}"
        if prefix:
            answer = f"{prefix}\n\n{answer}".strip()
        if trace.result:
            trace.result["answer"] = answer
            trace.result["sources"] = result.sources
        return _deliver_thread_answer(
            thread,
            answer,
            sources=result.sources,
            trace=trace,
            dialogue=dialogue,
            care=care,
            channel=channel,
            adapter=adapter,
            account_id=account_id,
            settings_for_tenant=settings_for_tenant,
            email_context=email_context,
        )
    finally:
        tenant_var.reset(tenant_token)
        scope_var.reset(scope_token)


def _answer_max(
    thread,
    user_text: str,
    dialogue: DialogueStore,
    care,
    account: ChannelAccount | None = None,
) -> int | None:
    account = account or _account_for_thread(thread, care, "max")
    return _answer_thread(
        thread,
        user_text,
        dialogue,
        care,
        channel="max",
        adapter=max_adapter_for(account),
        account=account,
    )


@router.post("/webhooks/vk")
async def vk_webhook(
    request: Request,
    dialogue: DialogueStore = Depends(get_dialogue_store),
    care=Depends(get_care_store),
) -> PlainTextResponse:
    account = _sole_active_account(care, "vk")
    return await _handle_vk_webhook(account, request, dialogue, care)


@router.post("/webhooks/{account_key}/vk")
async def vk_webhook_account(
    account_key: str,
    request: Request,
    dialogue: DialogueStore = Depends(get_dialogue_store),
    care=Depends(get_care_store),
) -> PlainTextResponse:
    account = _require_account(care, account_key, "vk")
    return await _handle_vk_webhook(account, request, dialogue, care)


async def _handle_vk_webhook(account: ChannelAccount, request: Request, dialogue: DialogueStore, care) -> PlainTextResponse:
    try:
        payload = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Bad JSON") from None
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Bad JSON")
    if payload.get("type") == "confirmation":
        confirmation = account_confirmation(account)
        if not confirmation:
            raise HTTPException(status_code=503, detail="VK confirmation is not configured")
        return PlainTextResponse(confirmation)

    adapter = vk_adapter_for(account)
    if account.mode != "mock":
        expected = account_callback_secret(account)
        supplied = str(payload.get("secret") or "")
        if not expected or not hmac.compare_digest(supplied, expected):
            raise HTTPException(status_code=403, detail="Bad webhook secret")
    event_id = str(payload.get("event_id") or "")
    if event_id and not care.remember_webhook_event(
        channel="vk", event_id=event_id, account_id=account.id
    ):
        return PlainTextResponse("ok")

    update = adapter.parse_update(payload)
    if update is None:
        return PlainTextResponse("ok")

    if update.kind == "message":
        thread = _thread_for(account, care, "vk", update.external_id)
        existing_profile = care.get_profile(thread.profile_id, tenant_id=thread.tenant_id) if thread else None
        identity = (
            _vk_user_profile(adapter, update.external_id)
            if thread is None or not (existing_profile and existing_profile.name)
            else {}
        )
        if update.ref:
            try:
                _bind_vk(
                    token=update.ref,
                    user_id=update.external_id,
                    peer_id=update.external_chat_id,
                    dialogue=dialogue,
                    care=care,
                    account=account,
                    user_name=identity.get("name", ""),
                )
                thread = _thread_for(account, care, "vk", update.external_id)
            except HTTPException as exc:
                logger.warning("VK link binding failed: %s", exc.detail)
        if thread is None:
            _start_vk_for_account(
                account=account,
                user_id=update.external_id,
                peer_id=update.external_chat_id,
                dialogue=dialogue,
                care=care,
                user_name=identity.get("name", ""),
            )
            thread = _thread_for(account, care, "vk", update.external_id)
        if thread is not None and identity:
            _apply_vk_identity(
                care=care,
                tenant_id=thread.tenant_id,
                profile_id=thread.profile_id,
                user_id=update.external_id,
                peer_id=update.external_chat_id,
                identity=identity,
            )
        if thread is not None:
            user_message_id = dialogue.record_user_message(
                thread.dialogue_session_id,
                tenant_id=thread.tenant_id,
                text=update.text,
                channel="vk",
                topic=update.text[:200],
            )
            try:
                care.record_message(
                    tenant_id=thread.tenant_id,
                    profile_id=thread.profile_id,
                    thread_id=thread.id,
                    session_id=thread.dialogue_session_id,
                    channel="vk",
                    direction="inbound",
                    text=update.text,
                    kind="dialog",
                    status="received",
                    dialogue_message_id=user_message_id,
                    external_message_id=update.external_message_id,
                    account_id=account.id,
                )
            except Exception:
                logger.info("duplicate VK inbound %s", update.external_message_id)
            asyncio.create_task(
                asyncio.to_thread(_answer_vk, thread, update.text, dialogue, care, account)
            )
        return PlainTextResponse("ok")

    if update.kind == "allow":
        thread = _thread_for(account, care, "vk", update.external_id)
        existing_profile = care.get_profile(thread.profile_id, tenant_id=thread.tenant_id) if thread else None
        identity = (
            _vk_user_profile(adapter, update.external_id)
            if thread is None or not (existing_profile and existing_profile.name)
            else {}
        )
        if thread is None:
            _start_vk_for_account(
                account=account,
                user_id=update.external_id,
                peer_id=update.external_chat_id or update.external_id,
                dialogue=dialogue,
                care=care,
                user_name=identity.get("name", ""),
            )
            thread = _thread_for(account, care, "vk", update.external_id)
        if thread is not None and identity:
            _apply_vk_identity(
                care=care,
                tenant_id=thread.tenant_id,
                profile_id=thread.profile_id,
                user_id=update.external_id,
                peer_id=update.external_chat_id or update.external_id,
                identity=identity,
            )
        if thread is not None:
            care.add_consent(
                thread.profile_id,
                tenant_id=thread.tenant_id,
                scope="care_messaging",
                channel="vk",
                granted=True,
                text_version="care-v1",
                source="vk_message_allow",
            )
        return PlainTextResponse("ok")

    if update.kind == "deny":
        thread = _thread_for(account, care, "vk", update.external_id)
        if thread is not None:
            care.set_thread_status(thread.id, status="blocked")
            care.add_consent(
                thread.profile_id,
                tenant_id=thread.tenant_id,
                scope="care_messaging",
                channel="vk",
                granted=False,
                text_version="care-v1",
                source="vk_message_deny",
            )
        return PlainTextResponse("ok")

    if update.kind == "typing":
        thread = _thread_for(account, care, "vk", update.external_id)
        if thread is not None:
            care.upsert_presence(
                thread.dialogue_session_id,
                tenant_id=thread.tenant_id,
                widget_open=False,
                visible=True,
                typing=True,
            )
        return PlainTextResponse("ok")

    return PlainTextResponse("ok")


@router.post("/webhooks/max")
async def max_webhook(
    request: Request,
    dialogue: DialogueStore = Depends(get_dialogue_store),
    care=Depends(get_care_store),
) -> dict:
    account = _sole_active_account(care, "max")
    return await _handle_max_webhook(account, request, dialogue, care)


@router.post("/webhooks/{account_key}/max")
async def max_webhook_account(
    account_key: str,
    request: Request,
    dialogue: DialogueStore = Depends(get_dialogue_store),
    care=Depends(get_care_store),
) -> dict:
    account = _require_account(care, account_key, "max")
    return await _handle_max_webhook(account, request, dialogue, care)


async def _handle_max_webhook(account: ChannelAccount, request: Request, dialogue: DialogueStore, care) -> dict:
    adapter = max_adapter_for(account)
    if account.mode != "mock":
        expected = account_webhook_secret(account)
        supplied = str(request.headers.get("x-max-bot-api-secret", ""))
        if not expected or not hmac.compare_digest(supplied, expected):
            raise HTTPException(status_code=403, detail="Bad webhook secret")
    try:
        payload = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Bad JSON") from None
    update = adapter.parse_update(payload if isinstance(payload, dict) else {})
    if update is None:
        return {"ok": True}
    if update.kind == "started":
        try:
            if update.payload:
                _bind_started(
                    token=update.payload,
                    user_id=update.external_id,
                    chat_id=update.external_chat_id,
                    dialogue=dialogue,
                    care=care,
                    account=account,
                    user_name=update.user_name,
                )
            else:
                _start_max_for_account(
                    account=account,
                    user_id=update.external_id,
                    chat_id=update.external_chat_id,
                    dialogue=dialogue,
                    care=care,
                    user_name=update.user_name,
                )
        except HTTPException as exc:
            logger.warning("MAX binding failed: %s", exc.detail)
        return {"ok": True}
    if update.kind == "message":
        thread = _thread_for(account, care, "max", update.external_id)
        if thread is None:
            return {"ok": True}
        care.ensure_profile_name(thread.profile_id, tenant_id=thread.tenant_id, name=update.user_name)
        message_id = dialogue.record_user_message(
            thread.dialogue_session_id,
            tenant_id=thread.tenant_id,
            text=update.text,
            channel="max",
            topic=update.text[:200],
        )
        try:
            care.record_message(
                tenant_id=thread.tenant_id,
                profile_id=thread.profile_id,
                thread_id=thread.id,
                session_id=thread.dialogue_session_id,
                channel="max",
                direction="inbound",
                text=update.text,
                kind="dialog",
                status="received",
                dialogue_message_id=message_id,
                external_message_id=update.external_message_id,
                account_id=account.id,
            )
        except Exception:
            # Duplicate webhook delivery: the same mid is already stored.
            logger.info("duplicate MAX inbound %s", update.external_message_id)
        asyncio.create_task(
            asyncio.to_thread(_answer_max, thread, update.text, dialogue, care, account)
        )
        return {"ok": True}
    if update.kind == "stopped":
        thread = _thread_for(account, care, "max", update.external_id)
        if thread is not None:
            care.set_thread_status(thread.id, status="blocked")
        return {"ok": True}
    return {"ok": True}
