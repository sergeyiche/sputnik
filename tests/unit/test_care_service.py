"""Care planner/executor: L1 nudge, contact ask, shadow and consent."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from packages.care.service import CareService
from packages.care.store import CareStore
from packages.dialogue.store import DialogueStore
from packages.platform.store import PlatformStore
from packages.skills.contacts import extract_contacts
from packages.skills.seeds import PARKINSON_WORKFLOW_SKILLS


@pytest.fixture()
def care_env(tmp_path: Path):
    db = tmp_path / "platform.db"
    platform = PlatformStore(db)
    tenant = platform.register(slug="acme", name="Acme", email="info@acme.org", password="secret123")
    platform.approve(tenant.id, prompt_path=str(tmp_path / "prompt.md"))
    platform.create_skill(tenant.id, PARKINSON_WORKFLOW_SKILLS[0])
    dialogue = DialogueStore(db)
    care = CareStore(db)
    service = CareService(care_store=care, dialogue=dialogue, platform_store=platform)
    return platform, tenant, dialogue, care, service


def _session(dialogue: DialogueStore, tenant_id: int, sid: str, text: str = "Хочу спросить про упражнения") -> str:
    return dialogue.record_exchange(
        sid,
        tenant_id=tenant_id,
        user_text=text,
        answer_text="Справочный ответ.",
        sources=[],
        topic=text,
    )


def test_nudge_is_sent_only_when_widget_is_present(care_env) -> None:
    _, tenant, dialogue, care, service = care_env
    care.update_settings(
        tenant.id,
        enabled=True,
        nudge_enabled=True,
        contact_ask_enabled=False,
        shadow_mode=False,
        nudge_delay_seconds=180,
    )
    sid = _session(dialogue, tenant.id, "care-nudge-0001")
    service.on_presence(sid, tenant_id=tenant.id, widget_open=True, visible=True)
    now = datetime.now(UTC) + timedelta(minutes=5)
    service.planner_tick(now=now)
    service.worker_tick(now=now)
    messages = dialogue.get(sid, tenant_id=tenant.id).messages
    assert len(messages) == 3
    assert messages[-1].channel == "widget"
    assert "продолжить" in messages[-1].content.lower()
    delivery = care.delivery_for_session(sid, tenant_id=tenant.id)
    assert delivery[messages[-1].id].status == "sent"
    assert delivery[messages[-1].id].kind == "nudge"

    absent = _session(dialogue, tenant.id, "care-nudge-0002")
    service.planner_tick(now=now)
    service.worker_tick(now=now)
    assert len(dialogue.get(absent, tenant_id=tenant.id).messages) == 2  # no presence -> skip


def test_contact_ask_waits_for_presence_and_opens_await_contact(care_env) -> None:
    _, tenant, dialogue, care, service = care_env
    care.update_settings(
        tenant.id,
        enabled=True,
        nudge_enabled=False,
        contact_ask_enabled=True,
        shadow_mode=False,
        contact_ask_delay_seconds=600,
    )
    sid = _session(dialogue, tenant.id, "care-ask-0001")
    now = datetime.now(UTC) + timedelta(minutes=11)
    service.planner_tick(now=now)
    service.worker_tick(now=now)
    assert len(dialogue.get(sid, tenant_id=tenant.id).messages) == 2

    service.on_presence(sid, tenant_id=tenant.id, widget_open=True, visible=True)
    service.worker_tick(now=now)
    messages = dialogue.get(sid, tenant_id=tenant.id).messages
    assert len(messages) == 3
    assert "оставьте номер" in messages[-1].content
    run = care_env[0].active_skill_run(tenant.id, sid)
    assert run is not None and run.step == "await_contact"
    profile = care.profile_for_session(sid, tenant_id=tenant.id)
    assert profile is not None and profile.contact_asked_at


def test_shadow_mode_records_but_does_not_write_to_dialogue(care_env) -> None:
    _, tenant, dialogue, care, service = care_env
    care.update_settings(
        tenant.id,
        enabled=True,
        nudge_enabled=True,
        contact_ask_enabled=False,
        shadow_mode=True,
        nudge_delay_seconds=180,
    )
    sid = _session(dialogue, tenant.id, "care-shadow-0001")
    service.on_presence(sid, tenant_id=tenant.id, widget_open=True, visible=True)
    now = datetime.now(UTC) + timedelta(minutes=5)
    service.planner_tick(now=now)
    service.worker_tick(now=now)
    assert len(dialogue.get(sid, tenant_id=tenant.id).messages) == 2
    with care._session() as conn:  # noqa: SLF001 - white-box assertion
        row = conn.execute("SELECT status, kind FROM care_messages WHERE session_id = ?", (sid,)).fetchone()
    assert row is not None
    assert row["status"] == "shadow"
    assert row["kind"] == "nudge"


def test_superseded_task_is_skipped(care_env) -> None:
    _, tenant, dialogue, care, service = care_env
    care.update_settings(tenant.id, enabled=True, nudge_enabled=True, contact_ask_enabled=False)
    sid = _session(dialogue, tenant.id, "care-superseded-0001")
    last = dialogue.last_user_message(sid, tenant_id=tenant.id)
    assert last is not None
    task = care.enqueue_task(
        tenant_id=tenant.id,
        kind="nudge",
        due_at=(datetime.now(UTC) - timedelta(minutes=1)).isoformat(),
        dedupe_key="test-superseded",
        session_id=sid,
        payload={"anchor_message_id": last.id, "topic": "старая тема"},
    )
    assert task is not None
    _session(dialogue, tenant.id, sid, "Новая тема")
    service.worker_tick(now=datetime.now(UTC))
    assert care.task_by_id(task.id).status == "skipped"  # type: ignore[union-attr]


def test_contact_capture_saves_contacts_and_consent(care_env) -> None:
    _, tenant, dialogue, care, service = care_env
    sid = _session(dialogue, tenant.id, "care-contact-0001")
    profile = care.create_profile(tenant.id)
    care.link_session(profile.id, sid, tenant_id=tenant.id)
    care.mark_contact_asked(profile.id, tenant_id=tenant.id)
    slots = extract_contacts("Меня зовут Анна, +7 999 123-45-67, MAX @anna")
    saved = service.on_contact_captured(tenant_id=tenant.id, session_id=sid, slots=slots)
    assert saved == 2
    contacts = care.contact_for_profile(profile.id, tenant_id=tenant.id)
    assert {item.channel for item in contacts} == {"phone", "max"}
    assert care.has_consent(profile.id, tenant_id=tenant.id, scope="care_messaging", channel="max")
    assert care.has_consent(profile.id, tenant_id=tenant.id, scope="care_messaging", channel="sms")
    assert care.has_consent(profile.id, tenant_id=tenant.id, scope="profile_storage")


def test_profile_update_task_is_executed(care_env) -> None:
    from tests.unit.test_care_profile import _LLM
    from packages.care.profile import ProfileUpdater

    platform, tenant, dialogue, care, _ = care_env
    care.update_settings(tenant.id, enabled=True, nudge_enabled=False, contact_ask_enabled=False)
    sid = _session(dialogue, tenant.id, "care-profile-task-0001", "Меня зовут Анна, очень тревожно из-за падений")
    profile = care.create_profile(tenant.id, name="Анна")
    care.link_session(profile.id, sid, tenant_id=tenant.id)
    care.add_consent(
        profile.id,
        tenant_id=tenant.id,
        scope="profile_storage",
        granted=True,
        text_version="care-v1",
        source="test",
    )
    updater = ProfileUpdater(
        care=care,
        dialogue=dialogue,
        llm=_LLM(
            {
                "no_changes": False,
                "summary": "Анна тревожится из-за падений.",
                "facts": [
                    {
                        "key": "mood.current",
                        "value": "тревога",
                        "confidence": 0.8,
                        "quote": "очень тревожно из-за падений",
                    }
                ],
            }
        ),
    )
    service = CareService(care_store=care, dialogue=dialogue, platform_store=platform, profile_updater=updater)
    now = datetime.now(UTC) + timedelta(minutes=2)
    service.planner_tick(now=now)
    service.worker_tick(now=now)
    saved = care.get_profile(profile.id, tenant_id=tenant.id)
    assert saved is not None and saved.card_version == 1


def test_l2_outreach_uses_bound_max_thread(care_env) -> None:
    from packages.messaging.max.adapter import MockMaxAdapter

    platform, tenant, dialogue, care, _ = care_env
    care.update_settings(
        tenant.id,
        enabled=True,
        nudge_enabled=False,
        contact_ask_enabled=True,
        shadow_mode=False,
        contact_ask_delay_seconds=600,
    )
    sid = _session(dialogue, tenant.id, "care-outreach-0001", "Хочу спросить про упражнения")
    profile = care.create_profile(tenant.id, name="Анна")
    care.link_session(profile.id, sid, tenant_id=tenant.id)
    care.upsert_contact(
        profile.id,
        tenant_id=tenant.id,
        channel="max",
        value="@anna",
        normalized="anna",
        status="bound",
        external_id="max-user-1",
    )
    care.add_consent(
        profile.id,
        tenant_id=tenant.id,
        scope="care_messaging",
        channel="max",
        granted=True,
        text_version="care-v1",
        source="test",
    )
    care.upsert_thread(
        tenant_id=tenant.id,
        profile_id=profile.id,
        channel="max",
        external_id="max-user-1",
        external_chat_id="max-chat-1",
        dialogue_session_id=sid,
    )
    service = CareService(
        care_store=care,
        dialogue=dialogue,
        platform_store=platform,
        max_adapter=MockMaxAdapter(),
    )
    now = datetime.now(UTC) + timedelta(minutes=11)
    service.planner_tick(now=now)
    service.worker_tick(now=now)
    messages = dialogue.get(sid, tenant_id=tenant.id).messages
    assert messages[-1].channel == "max"
    assert "Здравствуйте" in messages[-1].content
    delivery = care.delivery_for_session(sid, tenant_id=tenant.id)
    assert delivery[messages[-1].id].kind == "outreach"
    assert delivery[messages[-1].id].status == "mock_sent"


def test_l2_outreach_uses_bound_vk_thread(care_env) -> None:
    from packages.messaging.vk.adapter import MockVkAdapter

    platform, tenant, dialogue, care, _ = care_env
    care.update_settings(
        tenant.id,
        enabled=True,
        nudge_enabled=False,
        contact_ask_enabled=True,
        shadow_mode=False,
        contact_ask_delay_seconds=600,
    )
    sid = _session(dialogue, tenant.id, "care-vk-outreach-0001", "Хочу спросить про упражнения")
    profile = care.create_profile(tenant.id, name="Анна")
    care.link_session(profile.id, sid, tenant_id=tenant.id)
    care.upsert_contact(
        profile.id,
        tenant_id=tenant.id,
        channel="vk",
        value="vk.com/anna",
        normalized="anna",
        status="bound",
        external_id="77",
        external_chat_id="77",
    )
    care.add_consent(
        profile.id,
        tenant_id=tenant.id,
        scope="care_messaging",
        channel="vk",
        granted=True,
        text_version="care-v1",
        source="test",
    )
    care.upsert_thread(
        tenant_id=tenant.id,
        profile_id=profile.id,
        channel="vk",
        external_id="77",
        external_chat_id="77",
        dialogue_session_id=sid,
    )
    service = CareService(
        care_store=care,
        dialogue=dialogue,
        platform_store=platform,
        vk_adapter=MockVkAdapter(),
    )
    now = datetime.now(UTC) + timedelta(minutes=11)
    service.planner_tick(now=now)
    service.worker_tick(now=now)
    messages = dialogue.get(sid, tenant_id=tenant.id).messages
    assert messages[-1].channel == "vk"
    delivery = care.delivery_for_session(sid, tenant_id=tenant.id)
    assert delivery[messages[-1].id].kind == "outreach"
    assert delivery[messages[-1].id].status == "mock_sent"


def test_profile_identity_fill_keeps_existing_name(care_env) -> None:
    _, tenant, _, care, _ = care_env
    profile = care.create_profile(tenant.id, name="")
    filled = care.ensure_profile_name(profile.id, tenant_id=tenant.id, name="Анна Иванова")
    assert filled is not None and filled.name == "Анна Иванова"
    kept = care.ensure_profile_name(profile.id, tenant_id=tenant.id, name="Другое имя")
    assert kept is not None and kept.name == "Анна Иванова"

    contact = care.bind_contact(
        profile.id,
        tenant_id=tenant.id,
        channel="vk",
        external_id="42",
        external_chat_id="42",
        value="@anna",
        normalized="anna",
    )
    assert contact.value == "@anna"
    assert contact.normalized == "anna"
    assert contact.status == "bound"


def test_vk_identity_fills_name_link_and_phone(care_env) -> None:
    from apps.api.app.api.routes.care import _apply_vk_identity

    _, tenant, _, care, _ = care_env
    profile = care.create_profile(tenant.id, name="")
    _apply_vk_identity(
        care=care,
        tenant_id=tenant.id,
        profile_id=profile.id,
        user_id="42",
        peer_id="42",
        identity={
            "name": "Анна Иванова",
            "screen_name": "anna",
            "phone": "+7 999 123-45-67",
        },
    )
    filled = care.get_profile(profile.id, tenant_id=tenant.id)
    assert filled is not None and filled.name == "Анна Иванова"
    contacts = care.contact_for_profile(profile.id, tenant_id=tenant.id)
    assert any(item.channel == "vk" and item.value == "@anna" for item in contacts)
    assert any(item.channel == "phone" and item.value == "+79991234567" for item in contacts)


def test_contact_ask_text_contains_bot_links() -> None:
    from packages.care.service import _contact_ask_text

    text = _contact_ask_text(
        "",
        max_link="https://max.ru/se15283646_bot",
        vk_link="https://vk.me/fondparkinson",
    )
    assert "Напишите, как вас зовут" in text
    assert "https://max.ru/se15283646_bot" in text
    assert "https://vk.me/fondparkinson" in text
