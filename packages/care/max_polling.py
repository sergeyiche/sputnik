"""Development-only MAX long polling.

Production uses the webhook (``MAX_MODE=webhook``); MAX recommends long polling
only for development and testing.  Polling is per channel account: a MAX bot
token belongs to exactly one tenant.
"""

from __future__ import annotations

import asyncio
import logging

from apps.api.app.channels import max_adapter_for
from apps.api.app.api.routes.care import (
    _answer_max,
    _bind_started,
    _start_max_for_account,
    _thread_for,
)
from apps.api.app.deps import get_care_store, get_dialogue_store
from packages.care.models import ChannelAccount

logger = logging.getLogger(__name__)


async def run_max_polling(
    account: ChannelAccount,
    *,
    stop: asyncio.Event | None = None,
    timeout: int = 30,
) -> None:
    stop = stop or asyncio.Event()
    marker: int | None = None
    adapter = max_adapter_for(account)
    logger.info("MAX long polling started for %s", account.key)
    while not stop.is_set():
        try:
            payload = await asyncio.to_thread(
                adapter.get_updates,
                marker=marker,
                timeout=timeout,
            )
            updates = payload.get("updates") or []
            for update in updates:
                if isinstance(update, dict):
                    await asyncio.to_thread(_handle_update, account, adapter, update)
            next_marker = payload.get("marker")
            if isinstance(next_marker, int):
                marker = next_marker
        except Exception as exc:  # noqa: BLE001 - keep the loop alive
            logger.warning("MAX polling error for %s: %s", account.key, exc)
            try:
                await asyncio.wait_for(stop.wait(), timeout=3)
            except asyncio.TimeoutError:
                pass
        except asyncio.CancelledError:
            break
    logger.info("MAX long polling stopped for %s", account.key)


def _handle_update(account: ChannelAccount, adapter, update: dict) -> None:
    parsed = adapter.parse_update(update)
    if parsed is None:
        return
    care = get_care_store()
    dialogue = get_dialogue_store()
    if parsed.kind == "started":
        try:
            if parsed.payload:
                _bind_started(
                    token=parsed.payload,
                    user_id=parsed.external_id,
                    chat_id=parsed.external_chat_id,
                    dialogue=dialogue,
                    care=care,
                    account=account,
                    user_name=parsed.user_name,
                )
            else:
                _start_max_for_account(
                    account=account,
                    user_id=parsed.external_id,
                    chat_id=parsed.external_chat_id,
                    dialogue=dialogue,
                    care=care,
                    user_name=parsed.user_name,
                )
        except Exception as exc:  # noqa: BLE001
            logger.warning("MAX polling binding failed: %s", exc)
        return
    if parsed.kind == "message":
        thread = _thread_for(account, care, "max", parsed.external_id)
        if thread is None:
            return
        care.ensure_profile_name(thread.profile_id, tenant_id=thread.tenant_id, name=parsed.user_name)
        message_id = dialogue.record_user_message(
            thread.dialogue_session_id,
            tenant_id=thread.tenant_id,
            text=parsed.text,
            channel="max",
            topic=parsed.text[:200],
        )
        try:
            care.record_message(
                tenant_id=thread.tenant_id,
                profile_id=thread.profile_id,
                thread_id=thread.id,
                session_id=thread.dialogue_session_id,
                channel="max",
                direction="inbound",
                text=parsed.text,
                kind="dialog",
                status="received",
                dialogue_message_id=message_id,
                external_message_id=parsed.external_message_id,
                account_id=account.id,
            )
        except Exception:
            logger.info("duplicate MAX inbound %s", parsed.external_message_id)
        _answer_max(thread, parsed.text, dialogue, care, account)
        return
    if parsed.kind == "stopped":
        thread = _thread_for(account, care, "max", parsed.external_id)
        if thread is not None:
            care.set_thread_status(thread.id, status="blocked")
