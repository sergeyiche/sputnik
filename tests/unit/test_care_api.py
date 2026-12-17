"""Care HTTP surface: mock MAX binding, mock message, widget poll/presence."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from apps.api.app import deps
from apps.api.app.config import settings
from apps.api.app.main import app
from packages.care.store import CareStore
from packages.dialogue.store import DialogueStore
from packages.platform.store import PlatformStore
from packages.skills.seeds import PARKINSON_WORKFLOW_SKILLS


@pytest.fixture()
def care_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(settings, "platform_db_path", str(tmp_path / "platform.db"))
    monkeypatch.setattr(settings, "data_root", str(tmp_path))
    monkeypatch.setattr(settings, "platform_base_domain", "spootnik.ru")
    monkeypatch.setattr(settings, "care_dev_mode", True)
    monkeypatch.setattr(settings, "max_mode", "mock")
    monkeypatch.setattr(settings, "vk_mode", "mock")
    monkeypatch.setattr(settings, "vk_callback_secret", "vk-secret")
    monkeypatch.setattr(settings, "vk_callback_confirmation", "vk-confirm")
    deps.reset_platform_store()
    platform = PlatformStore(tmp_path / "platform.db")
    tenant = platform.register(slug="acme", name="Acme", email="info@acme.org", password="secret123")
    platform.approve(tenant.id, prompt_path=str(tmp_path / "prompt.md"))
    platform.create_skill(tenant.id, PARKINSON_WORKFLOW_SKILLS[0])
    dialogue = DialogueStore(tmp_path / "platform.db")
    care = CareStore(tmp_path / "platform.db")
    care.update_settings(tenant.id, enabled=True, shadow_mode=False)
    max_secret = tmp_path / "max-acme.json"
    max_secret.write_text(
        json.dumps({"token": "", "webhook_secret": "ignored-in-mock", "bot_username": "acme_bot"}),
        encoding="utf-8",
    )
    max_account = care.create_account(
        key="max-acme",
        provider="max",
        tenant_id=tenant.id,
        status="active",
        mode="mock",
        credentials_ref=str(max_secret),
        config={"bot_username": "acme_bot"},
    )
    care.create_tenant_channel(
        tenant_id=tenant.id,
        account_id=max_account.id,
        channel="max",
        address="@acme_bot",
        enabled=True,
    )
    vk_secret = tmp_path / "vk-acme.json"
    vk_secret.write_text(
        json.dumps(
            {
                "token": "vk-token",
                "callback_secret": "vk-secret",
                "callback_confirmation": "vk-confirm",
                "group_id": "mock",
                "community_name": "acme",
            }
        ),
        encoding="utf-8",
    )
    vk_account = care.create_account(
        key="vk-acme",
        provider="vk",
        tenant_id=tenant.id,
        status="active",
        mode="mock",
        credentials_ref=str(vk_secret),
        config={"group_id": "mock", "community_name": "acme"},
    )
    care.create_tenant_channel(
        tenant_id=tenant.id,
        account_id=vk_account.id,
        channel="vk",
        address="@acme",
        enabled=True,
    )
    try:
        yield TestClient(app), platform, tenant, dialogue, care
    finally:
        deps.reset_platform_store()


def _headers(session: str | None = None) -> dict[str, str]:
    headers = {"host": "acme.spootnik.ru"}
    if session:
        headers["x-session-id"] = session
    return headers


def test_mock_max_binding_and_inbound_message(care_client) -> None:
    client, _, tenant, dialogue, care = care_client
    sid = dialogue.record_exchange(
        "sess-care-api-0001",
        tenant_id=tenant.id,
        user_text="Хочу спросить про упражнения",
        answer_text="Ответ",
        sources=[],
        topic="упражнения",
    )
    profile = care.create_profile(tenant.id, name="Анна")
    care.link_session(profile.id, sid, tenant_id=tenant.id)
    token = care.create_link_token(tenant_id=tenant.id, profile_id=profile.id, channel="max", session_id=sid)

    response = client.post(
        "/v1/care/mock/bot_started",
        headers=_headers(),
        json={"token": token, "chat_id": "mock-chat-1", "user_id": "mock-user-1"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["session_id"] == sid
    thread = care.thread_by_external_any(channel="max", external_id="mock-user-1")
    assert thread is not None
    loaded = dialogue.get(sid, tenant_id=tenant.id)
    assert loaded is not None
    assert loaded.messages[-1].channel == "max"

    sent = client.post(
        "/v1/care/mock/message",
        headers=_headers(),
        json={"chat_id": "mock-chat-1", "user_id": "mock-user-1", "text": "Спасибо, завтра продолжу"},
    )
    assert sent.status_code == 200, sent.text
    loaded = dialogue.get(sid, tenant_id=tenant.id)
    assert loaded is not None
    assert [item.channel for item in loaded.messages[-2:]] == ["max", "max"]
    assert loaded.messages[-2].role == "user"


def test_max_empty_message_does_not_reach_rag(care_client, monkeypatch) -> None:
    from apps.api.app.api.routes import care as care_module

    client, _, tenant, dialogue, care = care_client

    class _Adapter:
        def send_text(self, external_id, text, **kwargs):
            from uuid import uuid4

            from packages.messaging.base import SendResult

            return SendResult.sent(f"mid-empty-{uuid4().hex}")

    monkeypatch.setattr(care_module, "max_adapter_for", lambda account: _Adapter())

    def _must_not_call_rag():
        raise AssertionError("empty input must not reach RAG")

    monkeypatch.setattr(care_module, "get_rag_pipeline", _must_not_call_rag)

    started = client.post(
        "/v1/care/mock/bot_started",
        headers=_headers(),
        json={
            "token": care.create_link_token(
                tenant_id=tenant.id,
                profile_id=care.create_profile(tenant.id, name="Анна").id,
                channel="max",
                session_id="sess-care-empty-1",
            ),
            "chat_id": "chat-empty-1",
            "user_id": "user-empty-1",
        },
    )
    assert started.status_code == 200, started.text
    thread = care.thread_by_external_any(channel="max", external_id="user-empty-1")
    assert thread is not None

    answer_id = care_module._answer_max(thread, "", dialogue, care)
    assert answer_id is not None
    loaded = dialogue.get(thread.dialogue_session_id, tenant_id=tenant.id)
    assert loaded is not None
    assert "не увидел текста" in loaded.messages[-1].content


def test_max_answer_gets_plain_source_link_and_stores_sources(care_client, monkeypatch) -> None:
    from apps.api.app.api.routes import care as care_module
    from packages.rag.pipeline import RAGResponse

    client, _, tenant, dialogue, care = care_client

    class _Rag:
        def query(self, question, history=None, **kwargs):
            return RAGResponse(
                answer="Дистония — это выкручивание конечности.",
                sources=[
                    {
                        "index": 1,
                        "title": "Питание",
                        "url": "/v1/knowledge/sources/Питание.pdf",
                    }
                ],
                chunks_used=1,
            )

    class _Adapter:
        def send_text(self, external_id, text, **kwargs):
            from uuid import uuid4

            from packages.messaging.base import SendResult

            return SendResult.sent(f"mid-source-{uuid4().hex}")

    monkeypatch.setattr(care_module, "get_rag_pipeline", lambda: _Rag())
    monkeypatch.setattr(care_module, "max_adapter_for", lambda account: _Adapter())

    started = client.post(
        "/v1/care/mock/bot_started",
        headers=_headers(),
        json={
            "token": care.create_link_token(
                tenant_id=tenant.id,
                profile_id=care.create_profile(tenant.id, name="Анна").id,
                channel="max",
                session_id="sess-care-source-1",
            ),
            "chat_id": "chat-source-1",
            "user_id": "user-source-1",
        },
    )
    assert started.status_code == 200, started.text
    thread = care.thread_by_external_any(channel="max", external_id="user-source-1")
    assert thread is not None

    answer_id = care_module._answer_max(thread, "Что такое дистония?", dialogue, care)
    assert answer_id is not None
    loaded = dialogue.get(thread.dialogue_session_id, tenant_id=tenant.id)
    assert loaded is not None
    final = loaded.messages[-1]
    assert "Материалы по теме" in final.content
    assert "https://acme.spootnik.ru/v1/knowledge/sources/" in final.content
    assert final.sources


def test_max_answer_applies_skills_like_widget(care_client, monkeypatch) -> None:
    from apps.api.app.api.routes import care as care_module
    from apps.api.app.api.routes import chat as chat_module
    from packages.rag import trace_cache
    from packages.rag.pipeline import RAGResponse
    from packages.skills.models import MatchedSkill, Skill
    from packages.skills.runtime import SkillTurn

    client, _, tenant, dialogue, care = care_client

    class _Rag:
        def query(self, question, history=None, **kwargs):
            return RAGResponse(answer="Ответ с навыком.", sources=[], chunks_used=1)

    monkeypatch.setattr(care_module, "get_rag_pipeline", lambda: _Rag())
    skill = Skill(
        id=1,
        tenant_id=tenant.id,
        name="eating-bp",
        title="Питание",
        skill_type="context",
        activation="always",
        description="Питание",
        body="Правила питания",
        priority=85,
        sticky_turns=0,
        enabled=True,
    )
    monkeypatch.setattr(
        chat_module,
        "apply_skills",
        lambda **kwargs: SkillTurn(
            matched=[MatchedSkill(skill=skill, score=1.0)],
            system_prompt="Промпт с навыком питания",
            search_query=kwargs["search_query"],
            boost_sources=["Питание.txt"],
            boost_limit=1,
            suggestions=(),
        ),
    )

    class _Adapter:
        def send_text(self, external_id, text, **kwargs):
            from uuid import uuid4

            from packages.messaging.base import SendResult

            return SendResult.sent(f"mid-skill-{uuid4().hex}")

    monkeypatch.setattr(care_module, "max_adapter_for", lambda account: _Adapter())
    started = client.post(
        "/v1/care/mock/bot_started",
        headers=_headers(),
        json={
            "token": care.create_link_token(
                tenant_id=tenant.id,
                profile_id=care.create_profile(tenant.id, name="Анна").id,
                channel="max",
                session_id="sess-care-skill-1",
            ),
            "chat_id": "chat-skill-1",
            "user_id": "user-skill-1",
        },
    )
    assert started.status_code == 200, started.text
    thread = care.thread_by_external_any(channel="max", external_id="user-skill-1")
    assert thread is not None

    answer_id = care_module._answer_max(thread, "Что нельзя есть при БП?", dialogue, care)
    assert answer_id is not None
    trace = trace_cache.get(tenant.slug, thread.dialogue_session_id, answer_id)
    assert trace is not None
    assert [item["name"] for item in trace["routing"]["skills"]] == ["eating-bp"]
    assert trace["routing"]["skill_effects"]["boost_sources"] == ["Питание.txt"]


def test_widget_poll_and_presence(care_client) -> None:
    client, _, tenant, dialogue, _ = care_client
    sid = dialogue.record_exchange(
        "sess-care-poll-0001",
        tenant_id=tenant.id,
        user_text="Вопрос",
        answer_text="Ответ",
        sources=[],
        topic="Вопрос",
    )
    presence = client.post(
        "/v1/care/presence",
        headers=_headers(sid),
        json={"open": True, "visible": True},
    )
    assert presence.status_code == 200
    assert presence.json()["ok"] is True

    poll = client.get("/v1/care/poll?after_id=0", headers=_headers(sid))
    assert poll.status_code == 200, poll.text
    data = poll.json()
    assert [item["channel"] for item in data["messages"]] == ["widget", "widget"]
    assert data["last_message_id"] >= 2
    assert data["messages"][0]["role"] == "user"
    assert data["messages"][1]["delivery_status"] == "delivered"


def test_optout_records_consent(care_client) -> None:
    client, _, tenant, dialogue, care = care_client
    sid = dialogue.record_exchange(
        "sess-care-optout-0001",
        tenant_id=tenant.id,
        user_text="Вопрос",
        answer_text="Ответ",
        sources=[],
        topic="Вопрос",
    )
    profile = care.create_profile(tenant.id)
    care.link_session(profile.id, sid, tenant_id=tenant.id)
    response = client.post("/v1/care/optout", headers=_headers(sid), json={"channel": "max"})
    assert response.status_code == 200
    assert not care.has_consent(profile.id, tenant_id=tenant.id, scope="care_messaging", channel="max")


def test_poll_returns_proactive_nudge_with_kind(care_client) -> None:
    client, _, tenant, dialogue, care = care_client
    care.update_settings(
        tenant.id,
        enabled=True,
        nudge_enabled=True,
        contact_ask_enabled=False,
        shadow_mode=False,
        nudge_delay_seconds=180,
    )
    sid = dialogue.record_exchange(
        "sess-care-poll-nudge",
        tenant_id=tenant.id,
        user_text="Хочу спросить про упражнения",
        answer_text="Ответ",
        sources=[],
        topic="упражнения",
    )
    service = deps.get_care_service()
    service.on_presence(sid, tenant_id=tenant.id, widget_open=True, visible=True)
    now = datetime.now(UTC) + timedelta(minutes=5)
    service.planner_tick(now=now)
    service.worker_tick(now=now)

    poll = client.get("/v1/care/poll?after_id=2", headers=_headers(sid))
    assert poll.status_code == 200, poll.text
    data = poll.json()
    assert len(data["messages"]) == 1
    assert data["messages"][0]["care_kind"] == "nudge"
    assert data["messages"][0]["delivery_status"] == "sent"


def test_direct_bot_start_uses_account_tenant(care_client) -> None:
    client, _, tenant, dialogue, care = care_client
    response = client.post(
        "/v1/care/webhooks/max",
        headers={**_headers(), "X-Max-Bot-Api-Secret": "ignored-in-mock"},
        json={
            "update_type": "bot_started",
            "chat_id": 10,
            "user": {"user_id": 20, "name": "Гость"},
        },
    )
    assert response.status_code == 200, response.text
    session_id = f"max-{tenant.id}-20"
    loaded = dialogue.get(session_id, tenant_id=tenant.id)
    assert loaded is not None
    assert loaded.messages and loaded.messages[-1].channel == "max"
    assert care.profile_for_session(session_id, tenant_id=tenant.id) is not None
    account = care.account_for_tenant(tenant.id, "max")
    thread = care.thread_by_external(
        tenant_id=tenant.id, channel="max", external_id="20", account_id=account.id
    )
    assert thread is not None


def test_max_question_gets_rag_answer(care_client, monkeypatch) -> None:
    from apps.api.app.api.routes import care as care_module
    from packages.rag.pipeline import RAGResponse

    client, _, tenant, dialogue, care = care_client

    class _Prompt:
        def active_text(self):
            return "Ты — Спутник."

    class _Rag:
        def query(self, question, history=None, **kwargs):
            return RAGResponse(answer="Ответ RAG для MAX.", sources=[], chunks_used=1)

    monkeypatch.setattr(care_module, "get_rag_pipeline", lambda: _Rag())
    monkeypatch.setattr(care_module, "get_system_prompt_store", lambda: _Prompt())
    care.update_settings(tenant.id, enabled=True, shadow_mode=False)

    class _Adapter:
        def __init__(self):
            self.target = ""
            self.count = 0

        def send_text(self, external_id, text, **kwargs):
            self.target = external_id
            self.count += 1
            from packages.messaging.base import SendResult

            return SendResult.sent(f"mid-test-{self.count}")

    adapter = _Adapter()
    monkeypatch.setattr(care_module, "max_adapter_for", lambda account: adapter)

    started = client.post(
        "/v1/care/mock/bot_started",
        headers=_headers(),
        json={"token": care.create_link_token(
            tenant_id=tenant.id,
            profile_id=care.create_profile(tenant.id, name="Анна").id,
            channel="max",
            session_id="sess-care-answer-1",
        ), "chat_id": "chat-answer-1", "user_id": "user-answer-1"},
    )
    assert started.status_code == 200, started.text
    thread = care.thread_by_external_any(channel="max", external_id="user-answer-1")
    assert thread is not None
    dialogue.record_user_message(
        thread.dialogue_session_id,
        tenant_id=tenant.id,
        text="Что помогает при треморе?",
        channel="max",
        topic="тремор",
    )
    answer_id = care_module._answer_max(thread, "Что помогает при треморе?", dialogue, care)
    assert answer_id is not None
    loaded = dialogue.get(thread.dialogue_session_id, tenant_id=tenant.id)
    assert loaded is not None
    assert loaded.messages[-1].channel == "max"
    assert "Ответ RAG" in loaded.messages[-1].content
    assert adapter.target == thread.external_id


def test_max_question_writes_json_trace(care_client, monkeypatch) -> None:
    from apps.api.app.api.routes import care as care_module
    from packages.rag import trace_cache
    from packages.rag.pipeline import RAGResponse

    client, _, tenant, dialogue, care = care_client

    class _Prompt:
        def active_text(self):
            return "Ты — Спутник."

        def active_meta(self):
            return {"mode": "default", "version_id": None, "created_at": None}

    class _Rag:
        def query(self, question, history=None, **kwargs):
            return RAGResponse(answer="Ответ RAG для MAX.", sources=[], chunks_used=1)

    monkeypatch.setattr(care_module, "get_rag_pipeline", lambda: _Rag())
    monkeypatch.setattr(care_module, "get_system_prompt_store", lambda: _Prompt())

    class _Adapter:
        def send_text(self, external_id, text, **kwargs):
            from uuid import uuid4

            from packages.messaging.base import SendResult

            return SendResult.sent(f"mid-trace-{uuid4().hex}")

    monkeypatch.setattr(care_module, "max_adapter_for", lambda account: _Adapter())
    started = client.post(
        "/v1/care/mock/bot_started",
        headers=_headers(),
        json={
            "token": care.create_link_token(
                tenant_id=tenant.id,
                profile_id=care.create_profile(tenant.id, name="Анна").id,
                channel="max",
                session_id="sess-care-trace-1",
            ),
            "chat_id": "chat-trace-1",
            "user_id": "user-trace-1",
        },
    )
    assert started.status_code == 200, started.text
    thread = care.thread_by_external_any(channel="max", external_id="user-trace-1")
    assert thread is not None
    answer_id = care_module._answer_max(thread, "Что помогает при треморе?", dialogue, care)
    assert answer_id is not None
    trace = trace_cache.get(tenant.slug, thread.dialogue_session_id, answer_id)
    assert trace is not None
    assert trace["kind"] == "answer_trace"
    assert trace["session"]["channel"] == "max"
    assert trace["result"]["status"] == "ok"
    assert "Ответ RAG" in trace["result"]["answer"]
    assert trace_cache.verify(answer_id)["ok"] is True


def test_vk_confirmation_and_secret(care_client) -> None:
    client, _, tenant, _, care = care_client
    confirmation = client.post("/v1/care/webhooks/vk", json={"type": "confirmation"})
    assert confirmation.status_code == 200
    assert confirmation.text == "vk-confirm"

    account = care.get_account_by_key("vk-acme")
    assert account is not None
    care.update_account(account.id, mode="live")
    bad = client.post(
        "/v1/care/webhooks/vk",
        json={"type": "unsupported", "secret": "bad"},
    )
    assert bad.status_code == 403
    good = client.post(
        "/v1/care/webhooks/vk",
        json={"type": "unsupported", "secret": "vk-secret"},
    )
    assert good.status_code == 200 and good.text == "ok"


def test_vk_message_creates_thread_and_is_deduplicated(care_client) -> None:
    client, _, tenant, dialogue, care = care_client
    payload = {
        "type": "message_new",
        "event_id": "vk-evt-1",
        "group_id": "mock",
        "object": {
            "message": {
                "from_id": 77,
                "peer_id": 77,
                "id": 100,
                "text": "Что помогает при треморе?",
                "date": 1790000000,
            }
        },
    }
    response = client.post("/v1/care/webhooks/vk", json=payload)
    assert response.status_code == 200, response.text
    assert response.text == "ok"
    thread = care.thread_by_external_any(channel="vk", external_id="77")
    assert thread is not None
    loaded = dialogue.get(thread.dialogue_session_id, tenant_id=tenant.id)
    assert loaded is not None
    assert any(item.channel == "vk" and item.role == "user" for item in loaded.messages)

    before = len(loaded.messages)
    again = client.post("/v1/care/webhooks/vk", json=payload)
    assert again.status_code == 200 and again.text == "ok"
    loaded_again = dialogue.get(thread.dialogue_session_id, tenant_id=tenant.id)
    assert loaded_again is not None
    assert len(loaded_again.messages) == before


def test_vk_question_gets_rag_answer(care_client, monkeypatch) -> None:
    from apps.api.app.api.routes import care as care_module
    from packages.rag.pipeline import RAGResponse

    client, _, tenant, dialogue, care = care_client

    class _Prompt:
        def active_text(self):
            return "Ты — Спутник."

    class _Rag:
        def query(self, question, history=None, **kwargs):
            return RAGResponse(answer="Ответ RAG для VK.", sources=[], chunks_used=1)

    monkeypatch.setattr(care_module, "get_rag_pipeline", lambda: _Rag())
    monkeypatch.setattr(care_module, "get_system_prompt_store", lambda: _Prompt())
    care.update_settings(tenant.id, enabled=True, shadow_mode=False)
    payload = {
        "type": "message_new",
        "event_id": "vk-evt-answer-1",
        "group_id": "mock",
        "object": {
            "message": {
                "from_id": 88,
                "peer_id": 88,
                "id": 101,
                "text": "Что помогает при треморе?",
            }
        },
    }
    assert client.post("/v1/care/webhooks/vk", json=payload).status_code == 200
    thread = care.thread_by_external_any(channel="vk", external_id="88")
    assert thread is not None
    answer_id = care_module._answer_vk(thread, "Что помогает при треморе?", dialogue, care)
    assert answer_id is not None
    loaded = dialogue.get(thread.dialogue_session_id, tenant_id=tenant.id)
    assert loaded is not None
    assert loaded.messages[-1].channel == "vk"
    assert "Ответ RAG для VK" in loaded.messages[-1].content


def test_custom_welcome_text_is_used(care_client) -> None:
    client, _, tenant, dialogue, care = care_client
    sid = "sess-custom-welcome"
    dialogue.record_user_message(sid, tenant_id=tenant.id, text="Привет", channel="widget")
    profile = care.create_profile(tenant.id, name="Анна")
    care.link_session(profile.id, sid, tenant_id=tenant.id)
    care.update_settings(
        tenant.id,
        enabled=True,
        shadow_mode=False,
        intro_text="Спутник Фонда",
        welcome_text="{intro}. Это наше приветствие из админки.",
    )
    token = care.create_link_token(tenant_id=tenant.id, profile_id=profile.id, channel="max", session_id=sid)
    response = client.post(
        "/v1/care/mock/bot_started",
        headers=_headers(),
        json={"token": token, "chat_id": "mock-chat-welcome", "user_id": "mock-user-welcome"},
    )
    assert response.status_code == 200, response.text
    loaded = dialogue.get(sid, tenant_id=tenant.id)
    assert loaded is not None
    welcome = next(item for item in loaded.messages if item.channel == "max")
    assert welcome.content == "Спутник Фонда. Это наше приветствие из админки."
