"""IMAP polling worker for dedicated email channel accounts."""

from __future__ import annotations

import asyncio
import hashlib
import logging
from pathlib import Path

from apps.api.app.api.routes.care import _answer_thread, _thread_for
from apps.api.app.channels import email_adapter_for
from apps.api.app.deps import get_care_store, get_dialogue_store, get_platform_store
from packages.care.models import ChannelAccount
from packages.messaging.email.adapter import EmailInbound

logger = logging.getLogger(__name__)


def _email_welcome(intro: str) -> str:
    intro = (intro or "").strip().rstrip(".")
    if intro:
        return f"{intro}. Спасибо за письмо — отвечаю на ваш вопрос."
    return "Спасибо за письмо — отвечаю на ваш вопрос."


def _reply_subject(subject: str) -> str:
    subject = (subject or "").strip()
    if not subject:
        return "ИИ-помощник «Спутник»"
    if subject.lower().startswith("re:"):
        return subject
    return f"Re: {subject}"


def _references(message: EmailInbound) -> str:
    parts = [part for part in (message.references, message.message_id) if part]
    return " ".join(parts).strip()


def _process_message(account: ChannelAccount, message: EmailInbound, *, care, dialogue) -> None:
    tenant = get_platform_store().get_by_id(account.tenant_id)
    if tenant is None or tenant.status != "active":
        return
    if not care.settings_for(tenant.id).enabled:
        return
    if message.auto or not message.text.strip():
        return
    normalized = message.from_email.strip().lower()
    if not normalized or normalized == (account.config.get("address") or "").strip().lower():
        return
    # Contact-request summaries are addressed to the same sales mailbox; never
    # treat them as a client email and start an answer loop.
    if message.subject.strip().startswith("[Спутник]"):
        return
    if not care.remember_webhook_event(
        channel="email", event_id=message.message_id, account_id=account.id
    ):
        return
    profile = care.profile_for_contact(tenant.id, "email", normalized)
    if profile is None:
        profile = care.create_profile(tenant.id, name=message.from_name or "")
    sessions = care.sessions_for_profile(profile.id, tenant_id=tenant.id, limit=1)
    if sessions:
        session_id = sessions[0]["session_id"]
    else:
        digest = hashlib.sha1(normalized.encode("utf-8")).hexdigest()[:12]
        session_id = f"email-{tenant.id}-{digest}"
    care.link_session(profile.id, session_id, tenant_id=tenant.id, linked_by="email")
    care.bind_contact(
        profile.id,
        tenant_id=tenant.id,
        channel="email",
        external_id=message.from_email,
        external_chat_id=message.from_email,
        value=message.from_email,
        normalized=normalized,
    )
    thread = _thread_for(account, care, "email", normalized)
    first_contact = thread is None
    if thread is None:
        thread = care.upsert_thread(
            tenant_id=tenant.id,
            profile_id=profile.id,
            channel="email",
            external_id=normalized,
            external_chat_id=message.from_email,
            dialogue_session_id=session_id,
            account_id=account.id,
        )
    dialogue.record_user_message(
        session_id,
        tenant_id=tenant.id,
        text=message.text,
        channel="email",
        topic=message.subject[:200],
    )
    care.record_message(
        tenant_id=tenant.id,
        profile_id=profile.id,
        thread_id=thread.id,
        session_id=session_id,
        channel="email",
        direction="inbound",
        text=message.text,
        kind="dialog",
        status="received",
        external_message_id=message.message_id,
        account_id=account.id,
    )
    adapter = email_adapter_for(account)
    intro = care.settings_for(tenant.id).intro_text
    prefix = _email_welcome(intro) if first_contact else ""
    _answer_thread(
        thread,
        message.text,
        dialogue,
        care,
        channel="email",
        adapter=adapter,
        account=account,
        email_context={
            "subject": _reply_subject(message.subject),
            "in_reply_to": message.message_id,
            "references": _references(message),
        },
        prefix=prefix,
    )


def _poll_once() -> None:
    care = get_care_store()
    dialogue = get_dialogue_store()
    for account in care.list_accounts(provider="email", active_only=True):
        if account.mode != "live":
            continue
        channel = care.get_tenant_channel(account.id)
        if channel is None or not channel.enabled:
            continue
        try:
            adapter = email_adapter_for(account)
            uidvalidity, last_uid = care.get_mail_state(account.id)
            result = adapter.poll(last_uid=last_uid, uidvalidity=uidvalidity)
        except Exception:  # noqa: BLE001 - one broken mailbox must not stop others
            logger.exception("email poll failed for account %s", account.key)
            continue
        if result.baseline:
            care.set_mail_state(
                account.id, uidvalidity=result.uidvalidity, last_uid=result.last_uid
            )
            logger.info(
                "email account %s baseline: uidvalidity=%s last_uid=%s",
                account.key,
                result.uidvalidity,
                result.last_uid,
            )
            continue
        for message in result.messages:
            try:
                _process_message(account, message, care=care, dialogue=dialogue)
            except Exception:  # noqa: BLE001
                logger.exception("email message failed account=%s uid=%s", account.key, message.uid)
        if result.uidvalidity or result.last_uid:
            care.set_mail_state(
                account.id, uidvalidity=result.uidvalidity, last_uid=result.last_uid
            )


async def run_email_worker(
    *,
    stop: asyncio.Event | None = None,
    poll_seconds: int = 15,
) -> None:
    stop = stop or asyncio.Event()
    interval = max(2, int(poll_seconds))
    logger.info("email worker started, poll=%ss", interval)
    while not stop.is_set():
        try:
            await asyncio.to_thread(_poll_once)
        except Exception:  # noqa: BLE001 - keep the loop alive
            logger.exception("email worker tick failed")
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval)
        except asyncio.TimeoutError:
            pass
    logger.info("email worker stopped")
