"""Chat answers carry suggestions: skill chips first, contextual generation otherwise."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from apps.api.app import deps
from apps.api.app.config import settings
from apps.api.app.main import app
from packages.platform.store import PlatformStore
from packages.rag.pipeline import RAGResponse

GENERATED = (
    "Как снизить тревогу вечером?\n"
    "Кому рассказать о своих страхах?\n"
    "Что помогает при апатии?"
)


class _FakeLLM:
    def __init__(self, content: str) -> None:
        self.content = content
        self.calls = 0

    def invoke(self, messages):  # noqa: ANN001 - langchain-compatible stub
        self.calls += 1
        return SimpleNamespace(content=self.content)


class _Rag:
    def __init__(self, llm: _FakeLLM) -> None:
        self.llm = llm

    def query(self, message: str, history: list | None = None, **kwargs: object) -> RAGResponse:
        return RAGResponse(
            answer=(
                "Тревога при болезни Паркинсона — частая и понятная реакция. "
                "Она может усиливаться из-за усталости и неопределённости. "
                "Попробуйте обсудить её с близким или специалистом."
            ),
            sources=[],
            chunks_used=0,
        )


@pytest.fixture()
def chat_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(settings, "platform_db_path", str(tmp_path / "platform.db"))
    monkeypatch.setattr(settings, "data_root", str(tmp_path))
    monkeypatch.setattr(settings, "platform_base_domain", "spootnik.ru")
    monkeypatch.setenv("FOLLOWUP_SUGGESTIONS_MODE", "llm")
    monkeypatch.setenv("SKILLS_ENABLED", "true")
    deps.reset_platform_store()

    prompt = tmp_path / "prompt.md"
    prompt.write_text("Ты — ассистент фонда.", encoding="utf-8")
    platform = PlatformStore(tmp_path / "platform.db")
    tenant = platform.register(
        slug="acme",
        name="Acme",
        email="info@acme.org",
        password="secret123",
    )
    platform.approve(tenant.id, prompt_path=str(prompt))

    llm = _FakeLLM(GENERATED)
    rag = _Rag(llm)
    app.dependency_overrides[deps.get_rag_pipeline] = lambda: rag
    app.dependency_overrides[deps.get_mailer] = lambda: None
    if hasattr(deps, "get_care_service"):
        app.dependency_overrides[deps.get_care_service] = lambda: None
    try:
        yield TestClient(app), platform, tenant, llm
    finally:
        app.dependency_overrides.clear()
        deps.reset_platform_store()


def _chat(client: TestClient, message: str, session: str = "chat-suggest-0001") -> dict:
    response = client.post(
        "/v1/chat",
        headers={"host": "acme.spootnik.ru", "x-session-id": session},
        json={"message": message, "stream": False},
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_context_skill_suggestions_are_returned_without_generation(chat_client) -> None:
    client, platform, tenant, llm = chat_client
    platform.create_skill(
        tenant.id,
        {
            "name": "psiho-bp",
            "title": "Психологическая поддержка",
            "type": "context",
            "activation": "always",
            "description": "Эмоциональная поддержка при болезни Паркинсона.",
            "body": "Отвечай бережно.",
            "config": {
                "suggestions": [
                    "Как бороться с апатией?",
                    "Что делать при тревоге?",
                    "Как улучшить сон и память?",
                    "Какие упражнения помогают при стрессе?",
                    "Куда обратиться за психологической помощью?",
                ]
            },
        },
    )

    body = _chat(client, "Мне очень тревожно")

    assert body["suggestions"] == [
        "Как бороться с апатией?",
        "Что делать при тревоге?",
        "Как улучшить сон и память?",
    ]
    assert llm.calls == 0


def test_context_generation_when_no_skill_has_suggestions(chat_client) -> None:
    client, _, _, llm = chat_client

    body = _chat(client, "Мне очень тревожно")

    assert body["suggestions"] == GENERATED.splitlines()
    assert llm.calls == 1


def test_off_mode_returns_no_suggestions(chat_client, monkeypatch: pytest.MonkeyPatch) -> None:
    client, platform, tenant, llm = chat_client
    platform.create_skill(
        tenant.id,
        {
            "name": "psiho-bp",
            "title": "Психологическая поддержка",
            "type": "context",
            "activation": "always",
            "description": "Эмоциональная поддержка при болезни Паркинсона.",
            "body": "Отвечай бережно.",
            "config": {"suggestions": ["Как справиться с тревогой?"]},
        },
    )
    monkeypatch.setenv("FOLLOWUP_SUGGESTIONS_MODE", "off")

    body = _chat(client, "Мне очень тревожно")

    assert body["suggestions"] == []
    assert llm.calls == 0
