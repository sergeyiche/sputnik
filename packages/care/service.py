"""Care planner/executor: deterministic L1 follow-up without a web request."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Callable

from packages.care.models import CareSettings, CareTask
from packages.care.store import CareStore
from packages.dialogue.store import DialogueStore
from packages.platform.store import PlatformStore
from packages.skills.workflow import start_await_contact

logger = logging.getLogger(__name__)

CONTACT_ASK_TEXT = (
    "Напишите, как вас зовут, и оставьте номер телефона или контакт "
    "в MAX или VK, чтобы оставаться на связи. Если захотите продолжить — я рядом."
)
CONTACT_ASK_WITH_NAME_TEXT = (
    "Если удобно, оставьте номер телефона или контакт в MAX или VK, чтобы оставаться на связи. "
    "Если захотите продолжить — я рядом."
)
CONSENT_ADDON = (
    "Оставляя контакт, вы соглашаетесь на обработку данных и сообщения помощника; "
    "отписаться можно словом «стоп»."
)
NUDGE_FALLBACK = "Если хотите, можем продолжить — я рядом. Что вам сейчас важнее обсудить?"


def _public_bot_links() -> tuple[str, str]:
    """Public links to the shared MAX/VK bots for the contact-request message."""
    import os

    max_user = os.getenv("MAX_BOT_USERNAME", "").strip().lstrip("@")
    vk_name = os.getenv("VK_COMMUNITY_NAME", "").strip().lstrip("@")
    return (
        f"https://max.ru/{max_user}" if max_user and max_user != "mock_bot" else "",
        f"https://vk.me/{vk_name}" if vk_name else "",
    )


class CareService:
    def __init__(
        self,
        *,
        care_store: CareStore,
        dialogue: DialogueStore,
        platform_store: PlatformStore,
        nudge_generator: Callable[[str, str], str] | None = None,
        profile_updater=None,
        max_adapter=None,
        vk_adapter=None,
        adapter_resolver=None,
        links_resolver=None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self.care = care_store
        self.dialogue = dialogue
        self.platform = platform_store
        self._nudge_generator = nudge_generator
        self._profile_updater = profile_updater
        self._max_adapter = max_adapter
        self._vk_adapter = vk_adapter
        self._adapter_resolver = adapter_resolver
        self._links_resolver = links_resolver
        self._now = now or (lambda: datetime.now(UTC))

    def _adapter(self, tenant_id: int, channel: str):
        if self._adapter_resolver is not None:
            try:
                return self._adapter_resolver(tenant_id, channel)
            except Exception:  # noqa: BLE001 - fail closed, never borrow another bot
                logger.exception("adapter resolver failed for tenant %s", tenant_id)
                return None
        return self._max_adapter if channel == "max" else self._vk_adapter

    def _links(self, tenant_id: int) -> tuple[str, str]:
        if self._links_resolver is not None:
            try:
                return self._links_resolver(tenant_id)
            except Exception:  # noqa: BLE001
                logger.exception("link resolver failed for tenant %s", tenant_id)
                return "", ""
        return _public_bot_links()

    def _max_link(self, tenant_id: int, token: str) -> str:
        max_link, _ = self._links(tenant_id)
        if max_link:
            return f"{max_link}?start={token}"
        return f"https://max.ru/{self._bot_username()}?start={token}"

    # -- public hooks -----------------------------------------------------

    def on_presence(
        self,
        session_id: str,
        *,
        tenant_id: int | None,
        widget_open: bool,
        visible: bool,
        typing: bool = False,
    ) -> None:
        self.care.upsert_presence(
            session_id,
            tenant_id=tenant_id,
            widget_open=widget_open,
            visible=visible,
            typing=typing,
        )
        if widget_open and visible:
            self.care.wake_presence(session_id)

    def on_contact_captured(
        self,
        *,
        tenant_id: int,
        session_id: str,
        slots,
        source: str = "widget_10m",
    ) -> int:
        """Persist deterministic contacts and the consent that came with them."""
        from packages.platform.emails import valid_email
        from packages.platform.phones import normalize_phone
        from packages.skills.contacts import ContactSlots

        if not isinstance(slots, ContactSlots):
            slots = ContactSlots.from_dict(slots or {})
        profile = self.care.profile_for_session(session_id, tenant_id=tenant_id)
        if profile is None:
            profile = self.care.create_profile(tenant_id, name=slots.name or "")
            self.care.link_session(profile.id, session_id, tenant_id=tenant_id, linked_by="contact")
        asked_recently = self.care.contact_asked_recently(profile.id, tenant_id=tenant_id, days=1)
        consent_source = "widget_10m" if asked_recently else "widget_intent"
        saved = 0

        if slots.phone:
            try:
                normalized_phone = normalize_phone(slots.phone)
            except ValueError:
                normalized_phone = ""
            if normalized_phone:
                self.care.upsert_contact(
                    profile.id,
                    tenant_id=tenant_id,
                    channel="phone",
                    value=slots.phone,
                    normalized=normalized_phone,
                    source=source,
                )
                saved += 1
                if asked_recently:
                    self.care.add_consent(
                        profile.id,
                        tenant_id=tenant_id,
                        scope="care_messaging",
                        channel="sms",
                        granted=True,
                        text_version="care-v1",
                        source=consent_source,
                    )
        if slots.email and valid_email(slots.email):
            self.care.upsert_contact(
                profile.id,
                tenant_id=tenant_id,
                channel="email",
                value=slots.email,
                normalized=slots.email.strip().lower(),
                source=source,
            )
            saved += 1
            if asked_recently:
                self.care.add_consent(
                    profile.id,
                    tenant_id=tenant_id,
                    scope="care_messaging",
                    channel="email",
                    granted=True,
                    text_version="care-v1",
                    source=consent_source,
                )
        if slots.vk:
            handle = slots.vk.strip().lstrip("@").lower()
            if handle:
                self.care.upsert_contact(
                    profile.id,
                    tenant_id=tenant_id,
                    channel="vk",
                    value=slots.vk,
                    normalized=handle,
                    source=source,
                )
                saved += 1
                if asked_recently:
                    self.care.add_consent(
                        profile.id,
                        tenant_id=tenant_id,
                        scope="care_messaging",
                        channel="vk",
                        granted=True,
                        text_version="care-v1",
                        source=consent_source,
                    )
        if slots.max:
            handle = slots.max.strip().lstrip("@").lower()
            if handle:
                self.care.upsert_contact(
                    profile.id,
                    tenant_id=tenant_id,
                    channel="max",
                    value=slots.max,
                    normalized=handle,
                    source=source,
                )
                saved += 1
                if asked_recently:
                    self.care.add_consent(
                        profile.id,
                        tenant_id=tenant_id,
                        scope="care_messaging",
                        channel="max",
                        granted=True,
                        text_version="care-v1",
                        source=consent_source,
                    )
        if asked_recently and saved:
            self.care.add_consent(
                profile.id,
                tenant_id=tenant_id,
                scope="profile_storage",
                channel="",
                granted=True,
                text_version="care-v1",
                source=consent_source,
            )
        self.care.touch_profile(profile.id, tenant_id=tenant_id)
        self.care.event(
            tenant_id=tenant_id,
            kind="contact_captured",
            profile_id=profile.id,
            session_id=session_id,
            payload={"contacts": saved, "consent_source": consent_source},
        )
        return saved

    def planner_tick(self, *, now: datetime | None = None) -> int:
        current = now or self._now()
        since = (current - timedelta(minutes=20)).isoformat()
        created = 0
        for activity in self.dialogue.recent_sessions(since=since, limit=200):
            settings = self.care.settings_for(activity.tenant_id)
            if not settings.enabled:
                continue
            try:
                t0 = datetime.fromisoformat(activity.last_user_at)
            except ValueError:
                continue
            if t0.tzinfo is None:
                t0 = t0.replace(tzinfo=UTC)
            if current < t0:
                continue
            if activity.last_user_channel != "widget":
                # MAX/SMS threads have their own L2 scenarios; L1 nudge is widget-only.
                continue
            anchor = activity.last_user_id
            if settings.nudge_enabled:
                task = self.care.enqueue_task(
                    tenant_id=activity.tenant_id,
                    kind="nudge",
                    due_at=(t0 + timedelta(seconds=settings.nudge_delay_seconds)).isoformat(),
                    dedupe_key=f"nudge:{activity.session_id}:{anchor}",
                    session_id=activity.session_id,
                    payload={"anchor_message_id": anchor, "topic": activity.topic},
                )
                if task is not None:
                    created += 1
            profile = self.care.profile_for_session(activity.session_id, tenant_id=activity.tenant_id)
            if profile is not None and self._profile_updater is not None:
                task = self.care.enqueue_task(
                    tenant_id=activity.tenant_id,
                    kind="profile_update",
                    due_at=(t0 + timedelta(seconds=60)).isoformat(),
                    dedupe_key=f"profile:{activity.session_id}:{anchor}",
                    session_id=activity.session_id,
                    profile_id=profile.id,
                    payload={"anchor_message_id": anchor},
                )
                if task is not None:
                    created += 1
            if settings.contact_ask_enabled:
                task = self.care.enqueue_task(
                    tenant_id=activity.tenant_id,
                    kind="contact_ask",
                    due_at=(t0 + timedelta(seconds=settings.contact_ask_delay_seconds)).isoformat(),
                    dedupe_key=f"contact-ask:{activity.session_id}:{anchor}",
                    session_id=activity.session_id,
                    payload={"anchor_message_id": anchor, "topic": activity.topic},
                )
                if task is not None:
                    created += 1
        return created

    def worker_tick(self, *, limit: int = 10, now: datetime | None = None) -> int:
        current = now or self._now()
        self.care.recover_leases()
        tasks = self.care.claim_due_tasks(limit=limit, now=current)
        processed = 0
        for task in tasks:
            try:
                self._execute(task, current)
            except Exception as exc:  # noqa: BLE001 - a task must not kill the tick
                logger.exception("care task %s failed: %s", task.id, exc)
                if task.attempts >= task.max_attempts:
                    self.care.finish_task(task.id, status="dead", error=str(exc))
                else:
                    delay = min(300, 30 * (2 ** max(0, task.attempts - 1)))
                    self.care.retry_task(
                        task.id,
                        due_at=(current + timedelta(seconds=delay)).isoformat(),
                        error=str(exc),
                    )
            processed += 1
        return processed

    # -- task execution ---------------------------------------------------

    def _execute(self, task: CareTask, current: datetime) -> None:
        settings = self.care.settings_for(task.tenant_id)
        if not settings.enabled:
            self.care.finish_task(task.id, status="skipped", error="care_disabled")
            return
        last = self.dialogue.last_user_message(task.session_id, tenant_id=task.tenant_id)
        anchor = int(task.payload.get("anchor_message_id") or 0)
        if last is None or last.id != anchor:
            self.care.finish_task(task.id, status="skipped", error="superseded")
            return

        profile = self.care.profile_for_session(task.session_id, tenant_id=task.tenant_id)
        if profile is not None and profile.paused_until:
            try:
                paused = datetime.fromisoformat(profile.paused_until)
            except ValueError:
                paused = None
            if paused is not None:
                if paused.tzinfo is None:
                    paused = paused.replace(tzinfo=UTC)
                if paused > current:
                    self.care.finish_task(task.id, status="skipped", error="paused")
                    return

        if task.kind == "nudge":
            self._nudge(task, settings, current)
        elif task.kind == "contact_ask":
            self._contact_ask(task, settings, current)
        elif task.kind == "profile_update":
            if self._profile_updater is None:
                self.care.finish_task(task.id, status="skipped", error="profile_updater_disabled")
            else:
                self._profile_updater.update(tenant_id=task.tenant_id, session_id=task.session_id)
                self.care.finish_task(task.id, status="done")
        else:
            self.care.finish_task(task.id, status="skipped", error="unknown_kind")

    def _nudge(self, task: CareTask, settings: CareSettings, current: datetime) -> None:
        if not settings.nudge_enabled:
            self.care.finish_task(task.id, status="skipped", error="nudge_disabled")
            return
        if not self.care.is_present(task.session_id, ttl_seconds=60):
            self.care.finish_task(task.id, status="skipped", error="no_presence")
            return
        if self.care.count_messages(task.session_id, kind="nudge") >= settings.max_nudges_per_session:
            self.care.finish_task(task.id, status="skipped", error="nudge_limit")
            return
        topic = str(task.payload.get("topic") or "")
        text = self._nudge_text(topic)
        if settings.shadow_mode:
            self.care.record_message(
                tenant_id=task.tenant_id,
                session_id=task.session_id,
                channel="widget",
                direction="outbound",
                text=text,
                kind="nudge",
                status="shadow",
            )
            self.care.finish_task(task.id, status="done", error="shadow")
            return
        message_id = self.dialogue.record_assistant_message(
            task.session_id,
            tenant_id=task.tenant_id,
            text=text,
            channel="widget",
            topic=topic or None,
        )
        profile = self.care.profile_for_session(task.session_id, tenant_id=task.tenant_id)
        self.care.record_message(
            tenant_id=task.tenant_id,
            session_id=task.session_id,
            channel="widget",
            direction="outbound",
            text=text,
            kind="nudge",
            status="sent",
            profile_id=profile.id if profile else None,
            dialogue_message_id=message_id,
        )
        self.care.event(
            tenant_id=task.tenant_id,
            kind="nudge_sent",
            session_id=task.session_id,
            payload={"message_id": message_id},
        )
        self.care.finish_task(task.id, status="done")

    def _contact_ask(self, task: CareTask, settings: CareSettings, current: datetime) -> None:
        if not settings.contact_ask_enabled:
            self.care.finish_task(task.id, status="skipped", error="contact_ask_disabled")
            return
        profile = self.care.profile_for_session(task.session_id, tenant_id=task.tenant_id)
        if profile is None:
            profile = self.care.create_profile(task.tenant_id)
            self.care.link_session(profile.id, task.session_id, tenant_id=task.tenant_id, linked_by="care")
        if self.care.has_contact(profile.id, tenant_id=task.tenant_id):
            self._outreach(profile, task, settings, current)
            self.care.finish_task(task.id, status="done")
            return
        if self.care.contact_asked_recently(
            profile.id,
            tenant_id=task.tenant_id,
            days=settings.contact_ask_cooldown_days,
        ):
            self.care.finish_task(task.id, status="skipped", error="contact_ask_cooldown")
            return
        if not self.care.is_present(task.session_id, ttl_seconds=60):
            self.care.wait_for_presence(task.id)
            return
        max_link, vk_link = self._links(task.tenant_id)
        text = _contact_ask_text(profile.name, max_link=max_link, vk_link=vk_link)
        if settings.shadow_mode:
            self.care.record_message(
                tenant_id=task.tenant_id,
                session_id=task.session_id,
                channel="widget",
                direction="outbound",
                text=text,
                kind="contact_ask",
                status="shadow",
                profile_id=profile.id,
            )
            self.care.finish_task(task.id, status="done", error="shadow")
            return
        message_id = self.dialogue.record_assistant_message(
            task.session_id,
            tenant_id=task.tenant_id,
            text=text,
            channel="widget",
        )
        self.care.record_message(
            tenant_id=task.tenant_id,
            session_id=task.session_id,
            channel="widget",
            direction="outbound",
            text=text,
            kind="contact_ask",
            status="sent",
            profile_id=profile.id,
            dialogue_message_id=message_id,
        )
        self.care.mark_contact_asked(profile.id, tenant_id=task.tenant_id)
        try:
            start_await_contact(self.platform, task.tenant_id, task.session_id)
        except Exception:
            logger.exception("could not start await_contact for session %s", task.session_id)
        self.care.event(
            tenant_id=task.tenant_id,
            kind="contact_asked",
            profile_id=profile.id,
            session_id=task.session_id,
            payload={"message_id": message_id},
        )
        self.care.finish_task(task.id, status="done")

    def _outreach(self, profile, task: CareTask, settings: CareSettings, current: datetime) -> None:
        """L2.1: first message in a bound MAX thread, or an invite to bind it."""
        contacts = self.care.contact_for_profile(profile.id, tenant_id=task.tenant_id)
        max_contact = next((item for item in contacts if item.channel == "max"), None)
        vk_contact = next((item for item in contacts if item.channel == "vk"), None)
        priority = list(settings.channel_priority)
        prefer_vk = vk_contact is not None and (
            max_contact is None
            or ("vk" in priority and "max" in priority and priority.index("vk") < priority.index("max"))
        )
        if prefer_vk:
            self._outreach_vk(profile, task, settings, current, vk_contact)
            return
        if max_contact is None:
            return
        thread = self.care.thread_for_session(task.session_id, tenant_id=task.tenant_id, channel="max")
        if thread is None and max_contact.external_id:
            thread = self.care.thread_by_external(
                tenant_id=task.tenant_id,
                channel="max",
                external_id=max_contact.external_id,
            )
        if thread is None or not max_contact.external_id:
            # No chat_id yet: leave the bound invite to the widget/email branch.
            if max_contact.status == "unverified":
                account = self.care.account_for_tenant(task.tenant_id, "max")
                token = self.care.create_link_token(
                    tenant_id=task.tenant_id,
                    profile_id=profile.id,
                    channel="max",
                    session_id=task.session_id,
                    account_id=account.id if account else 0,
                )
                intro = settings.intro_text
                text = (
                    f"{intro}. Чтобы продолжить в MAX, нажмите на ссылку: "
                    f"{self._max_link(task.tenant_id, token)} "
                    "Ссылка действует час."
                )
                if settings.shadow_mode:
                    self.care.record_message(
                        tenant_id=task.tenant_id,
                        profile_id=profile.id,
                        session_id=task.session_id,
                        channel="widget",
                        direction="outbound",
                        text=text,
                        kind="invite",
                        status="shadow",
                    )
                    return
                if self.care.is_present(task.session_id, ttl_seconds=60):
                    message_id = self.dialogue.record_assistant_message(
                        task.session_id,
                        tenant_id=task.tenant_id,
                        text=text,
                        channel="widget",
                    )
                    self.care.record_message(
                        tenant_id=task.tenant_id,
                        profile_id=profile.id,
                        session_id=task.session_id,
                        channel="widget",
                        direction="outbound",
                        text=text,
                        kind="invite",
                        status="sent",
                        dialogue_message_id=message_id,
                    )
            return
        if not self.care.has_consent(profile.id, tenant_id=task.tenant_id, scope="care_messaging", channel="max"):
            return
        adapter = self._adapter(task.tenant_id, "max")
        if adapter is None:
            return
        max_account = self.care.account_for_tenant(task.tenant_id, "max")
        last = self.dialogue.last_user_message(task.session_id, tenant_id=task.tenant_id)
        topic = " ".join((last.content if last else "").split())[:140]
        name = f", {profile.name}" if profile.name else ""
        text = (
            f"Здравствуйте{name}! {settings.intro_text}. "
            + (f"Вы ранее интересовались «{topic}». " if topic else "")
            + "Если хотите, продолжим — я рядом. Если не хотите получать сообщения — напишите «стоп»."
        )
        if settings.shadow_mode:
            self.care.record_message(
                tenant_id=task.tenant_id,
                profile_id=profile.id,
                thread_id=thread.id,
                session_id=task.session_id,
                channel="max",
                direction="outbound",
                text=text,
                kind="outreach",
                status="shadow",
            )
            return
        message_id = self.dialogue.record_assistant_message(
            task.session_id,
            tenant_id=task.tenant_id,
            text=text,
            channel="max",
        )
        send = adapter.send_text(max_contact.external_id, text)
        self.care.record_message(
            tenant_id=task.tenant_id,
            profile_id=profile.id,
            thread_id=thread.id,
            session_id=task.session_id,
            channel="max",
            direction="outbound",
            text=text,
            kind="outreach",
            status=send.status,
            dialogue_message_id=message_id,
            external_message_id=send.external_message_id,
            error=send.error,
            account_id=max_account.id if max_account else 0,
        )
        self.care.event(
            tenant_id=task.tenant_id,
            kind="outreach_sent",
            profile_id=profile.id,
            session_id=task.session_id,
            payload={"thread_id": thread.id, "status": send.status},
        )

    def _outreach_vk(self, profile, task: CareTask, settings: CareSettings, current: datetime, contact) -> None:
        thread = self.care.thread_for_session(task.session_id, tenant_id=task.tenant_id, channel="vk")
        if thread is None and contact.external_id:
            thread = self.care.thread_by_external(
                tenant_id=task.tenant_id,
                channel="vk",
                external_id=contact.external_id,
            )
        if thread is None or not contact.external_id:
            if contact.status == "unverified":
                account = self.care.account_for_tenant(task.tenant_id, "vk")
                token = self.care.create_link_token(
                    tenant_id=task.tenant_id,
                    profile_id=profile.id,
                    channel="vk",
                    session_id=task.session_id,
                    account_id=account.id if account else 0,
                )
                text = (
                    f"{settings.intro_text}. Чтобы продолжить во ВКонтакте, напишите боту: "
                    f"{self._vk_link(task.tenant_id, token)} "
                    "Ссылка действует час."
                )
                if settings.shadow_mode:
                    self.care.record_message(
                        tenant_id=task.tenant_id,
                        profile_id=profile.id,
                        session_id=task.session_id,
                        channel="widget",
                        direction="outbound",
                        text=text,
                        kind="invite",
                        status="shadow",
                    )
                    return
                if self.care.is_present(task.session_id, ttl_seconds=60):
                    message_id = self.dialogue.record_assistant_message(
                        task.session_id,
                        tenant_id=task.tenant_id,
                        text=text,
                        channel="widget",
                    )
                    self.care.record_message(
                        tenant_id=task.tenant_id,
                        profile_id=profile.id,
                        session_id=task.session_id,
                        channel="widget",
                        direction="outbound",
                        text=text,
                        kind="invite",
                        status="sent",
                        dialogue_message_id=message_id,
                    )
            return
        if not self.care.has_consent(profile.id, tenant_id=task.tenant_id, scope="care_messaging", channel="vk"):
            return
        adapter = self._adapter(task.tenant_id, "vk")
        if adapter is None:
            return
        vk_account = self.care.account_for_tenant(task.tenant_id, "vk")
        last = self.dialogue.last_user_message(task.session_id, tenant_id=task.tenant_id)
        topic = " ".join((last.content if last else "").split())[:140]
        name = f", {profile.name}" if profile.name else ""
        text = (
            f"Здравствуйте{name}! {settings.intro_text}. "
            + (f"Вы ранее интересовались «{topic}». " if topic else "")
            + "Если хотите, продолжим — я рядом. Если не хотите получать сообщения — напишите «стоп»."
        )
        if settings.shadow_mode:
            self.care.record_message(
                tenant_id=task.tenant_id,
                profile_id=profile.id,
                thread_id=thread.id,
                session_id=task.session_id,
                channel="vk",
                direction="outbound",
                text=text,
                kind="outreach",
                status="shadow",
            )
            return
        message_id = self.dialogue.record_assistant_message(
            task.session_id,
            tenant_id=task.tenant_id,
            text=text,
            channel="vk",
        )
        send = adapter.send_text(contact.external_chat_id or contact.external_id, text)
        self.care.record_message(
            tenant_id=task.tenant_id,
            profile_id=profile.id,
            thread_id=thread.id,
            session_id=task.session_id,
            channel="vk",
            direction="outbound",
            text=text,
            kind="outreach",
            status=send.status,
            dialogue_message_id=message_id,
            external_message_id=send.external_message_id,
            error=send.error,
            account_id=vk_account.id if vk_account else 0,
        )
        if send.status in {"privacy_restricted", "blocked"}:
            self.care.event(
                tenant_id=task.tenant_id,
                kind="vk_privacy_restricted",
                profile_id=profile.id,
                session_id=task.session_id,
                payload={"error": send.error},
            )

    def _vk_link(self, tenant_id: int, token: str) -> str:
        import os

        _, vk_link = self._links(tenant_id)
        if vk_link:
            separator = "&" if "?" in vk_link else "?"
            return f"{vk_link}{separator}ref={token}&ref_source=care"
        name = os.getenv("VK_COMMUNITY_NAME", "").strip()
        if name:
            return f"https://vk.me/{name}?ref={token}&ref_source=care"
        group_id = os.getenv("VK_GROUP_ID", "").strip()
        if group_id:
            return f"https://vk.com/write-{group_id}?ref={token}&ref_source=care"
        return f"https://vk.com/?ref={token}"

    def _bot_username(self) -> str:
        import os

        return os.getenv("MAX_BOT_USERNAME", "").strip() or "mock_bot"

    def _nudge_text(self, topic: str) -> str:
        if self._nudge_generator is not None:
            try:
                text = self._nudge_generator(topic, "").strip()
                if text:
                    return text[:400]
            except Exception:
                logger.exception("nudge generator failed, using fallback")
        compact = " ".join(topic.split())
        if not compact:
            return NUDGE_FALLBACK
        if len(compact) > 120:
            compact = compact[:119].rstrip() + "…"
        return (
            f"Если хотите, можем продолжить — я рядом. Вы спрашивали про «{compact}». "
            "Что вам сейчас важнее обсудить?"
        )[:400]


def _contact_ask_text(name: str, *, max_link: str = "", vk_link: str = "") -> str:
    base = CONTACT_ASK_WITH_NAME_TEXT if name.strip() else CONTACT_ASK_TEXT
    links = []
    if max_link:
        links.append(f"MAX: {max_link}")
    if vk_link:
        links.append(f"VK: {vk_link}")
    if links:
        base = (
            f"{base}\n\nВы также можете обратиться ко мне за помощью через "
            f"{' или '.join(links)}."
        )
    return f"{base}\n\n{CONSENT_ADDON}"
