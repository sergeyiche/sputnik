"""Admin session exposes trace availability and the trace endpoint reads the JSON file."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from apps.api.app import deps
from apps.api.app.config import settings
from apps.api.app.main import app
from packages.dialogue.store import DialogueStore
from packages.platform.store import PlatformStore
from packages.rag.trace import TurnTrace
from packages.rag.trace_cache import write as write_trace_cache


@pytest.fixture()
def trace_admin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(settings, "platform_db_path", str(tmp_path / "platform.db"))
    monkeypatch.setattr(settings, "data_root", str(tmp_path))
    monkeypatch.setattr(settings, "platform_base_domain", "spootnik.ru")
    monkeypatch.setenv("ANSWER_TRACE_ENABLED", "true")
    monkeypatch.setenv("ANSWER_TRACE_CACHE_ENABLED", "true")
    monkeypatch.setenv("ANSWER_TRACE_CACHE_DIR", str(tmp_path / "trace-cache"))
    deps.reset_platform_store()
    platform = PlatformStore(tmp_path / "platform.db")
    tenant = platform.register(slug="acme", name="Acme", email="info@acme.org", password="secret123")
    platform.approve(tenant.id, prompt_path=str(tmp_path / "prompt.md"))
    dialogue = DialogueStore(tmp_path / "platform.db")
    try:
        client = TestClient(app)
        login = client.post(
            "/v1/admin/login",
            headers={"host": "acme.spootnik.ru"},
            json={"username": "info@acme.org", "password": "secret123"},
        )
        assert login.status_code == 200, login.text
        yield client, tenant, dialogue
    finally:
        deps.reset_platform_store()


def _store_trace(tenant, dialogue: DialogueStore) -> tuple[str, int]:
    sid, message_id = dialogue.record_exchange(
        "sess-trace-0001",
        tenant_id=tenant.id,
        user_text="Вопрос",
        answer_text="Ответ [1].",
        sources=[],
        topic="Вопрос",
        return_ids=True,
    )
    trace = TurnTrace.start(
        tenant=tenant,
        session_id=sid,
        question="Вопрос",
        stream=False,
    )
    trace.session["message_id"] = message_id
    trace.set_result(status="ok", answer="Ответ [1].", llm_called=True, sources=[])
    write_trace_cache(trace.to_dict())
    return sid, message_id


def test_session_marks_trace_and_endpoint_reads_it(trace_admin) -> None:
    client, tenant, dialogue = trace_admin
    sid, message_id = _store_trace(tenant, dialogue)
    headers = {"host": "acme.spootnik.ru"}

    transcript = client.get(f"/v1/admin/sessions/{sid}", headers=headers)
    assert transcript.status_code == 200, transcript.text
    assistant = [item for item in transcript.json()["messages"] if item["role"] == "assistant"][-1]
    assert assistant["trace_available"] is True

    response = client.get(
        f"/v1/admin/sessions/{sid}/messages/{assistant['id']}/trace",
        headers=headers,
    )
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    payload = response.json()
    assert payload["trace"]["kind"] == "answer_trace"
    assert payload["trace"]["session"]["message_id"] == message_id
    assert payload["cache"]["sha256"]


def test_missing_trace_is_404(trace_admin) -> None:
    client, tenant, dialogue = trace_admin
    sid = dialogue.record_exchange(
        "sess-trace-0001",
        tenant_id=tenant.id,
        user_text="Вопрос",
        answer_text="Ответ",
        sources=[],
        topic="Вопрос",
    )
    headers = {"host": "acme.spootnik.ru"}
    transcript = client.get(f"/v1/admin/sessions/{sid}", headers=headers)
    assistant = [item for item in transcript.json()["messages"] if item["role"] == "assistant"][-1]
    assert assistant["trace_available"] is False

    response = client.get(
        f"/v1/admin/sessions/{sid}/messages/{assistant['id']}/trace",
        headers=headers,
    )
    assert response.status_code == 404


def test_user_message_has_no_trace(trace_admin) -> None:
    client, tenant, dialogue = trace_admin
    sid = dialogue.record_exchange(
        "sess-trace-0001",
        tenant_id=tenant.id,
        user_text="Вопрос",
        answer_text="Ответ",
        sources=[],
        topic="Вопрос",
    )
    headers = {"host": "acme.spootnik.ru"}
    transcript = client.get(f"/v1/admin/sessions/{sid}", headers=headers)
    user = next(item for item in transcript.json()["messages"] if item["role"] == "user")
    assert user["trace_available"] is False
    response = client.get(
        f"/v1/admin/sessions/{sid}/messages/{user['id']}/trace",
        headers=headers,
    )
    assert response.status_code == 404
