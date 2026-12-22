"""Read-only agent API: capabilities, link resolution and bundle access."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator

from apps.api.app import deps
from apps.api.app.config import settings
from apps.api.app.main import app
from packages.dialogue.store import DialogueStore
from packages.platform.store import PlatformStore
from packages.rag.trace import TurnTrace
from packages.rag.trace_cache import write as write_trace_cache

SID = "sess-quality-0001"
SCHEMA_PATH = Path(__file__).resolve().parents[2] / "docs" / "schemas" / "quality-bundle.schema.json"


def _write_trace(tenant, sid: str, message_id: int, question: str) -> None:
    trace = TurnTrace.start(
        tenant=tenant,
        session_id=sid,
        question=question,
        stream=False,
        channel="widget",
    )
    trace.session["message_id"] = message_id
    trace.build = {"commit": "abc1234", "index_id": "idx-acme", "chroma_collection": "acme_kb"}
    trace.routing = {"branch": "answer", "search_query": question, "skills": []}
    trace.retrieval = {
        "query": question,
        "top_k": 5,
        "chunks": [
            {
                "source": "Питание.txt",
                "chunk_index": 1,
                "score": 0.2,
                "in_context": True,
                "cited": False,
                "content": "Питание.",
            }
        ],
    }
    trace.prompt = {"mode": "version", "version_id": "v1", "system": "Промпт"}
    trace.model = {"provider": "gigachat", "name": "GigaChat-2", "temperature": 0.3}
    trace.set_result(status="ok", answer="Ответ.", llm_called=True)
    write_trace_cache(trace.to_dict())


def _token(
    grants,
    tenant,
    *,
    scopes: tuple[str, ...] = ("quality:read",),
    constraints: dict | None = None,
) -> str:
    issued = grants.create_grant(
        tenant_id=tenant.id,
        issued_by="info@acme.org",
        reason="Тест",
        scopes=scopes,
        constraints=constraints,
    )
    return grants.exchange_claim(issued.claim_code).access_token


@pytest.fixture()
def quality_api(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(settings, "platform_db_path", str(tmp_path / "platform.db"))
    monkeypatch.setattr(settings, "data_root", str(tmp_path))
    monkeypatch.setattr(settings, "platform_base_domain", "spootnik.ru")
    deps.reset_platform_store()
    platform = PlatformStore(tmp_path / "platform.db")
    tenant = platform.register(
        slug="acme",
        name="Acme",
        email="info@acme.org",
        password="secret123",
    )
    tenant = platform.approve(tenant.id, prompt_path=str(tmp_path / "prompt.md"))
    dialogue = DialogueStore(tmp_path / "platform.db")
    sid, message_id = dialogue.record_exchange(
        SID,
        tenant_id=tenant.id,
        user_text="Что нельзя есть?",
        answer_text="Ответ.",
        sources=[],
        topic="Питание",
        return_ids=True,
    )
    _write_trace(tenant, sid, message_id, "Что нельзя есть?")
    grants = deps.get_agent_grant_store()
    token = _token(grants, tenant)
    client = TestClient(app)
    try:
        yield {
            "client": client,
            "tenant": tenant,
            "dialogue": dialogue,
            "sid": sid,
            "message_id": message_id,
            "grants": grants,
            "platform": platform,
            "db_path": tmp_path / "platform.db",
            "token": token,
        }
    finally:
        client.close()
        deps.reset_platform_store()


def _headers(token: str) -> dict[str, str]:
    return {"authorization": f"Bearer {token}"}


def test_capabilities_are_authenticated_and_describe_the_token(quality_api) -> None:
    client = quality_api["client"]
    assert client.get("/v1/agent/capabilities").status_code == 401

    response = client.get("/v1/agent/capabilities", headers=_headers(quality_api["token"]))
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["api_version"] == "2026-12-22"
    assert body["tenant"]["slug"] == "acme"
    assert body["grant"]["scopes"] == ["quality:read"]
    assert body["mcp"]["enabled"] is False
    assert body["limits"]["resolve_candidates"] == 20
    assert body["limits"]["sessions_default_limit"] == 30
    assert body["limits"]["sessions_max_limit"] == 100
    names = {tool["name"] for tool in body["tools"]}
    assert {
        "quality.capabilities",
        "quality.resolve_link",
        "quality.get_bundle",
    } <= names
    assert "quality.list_sessions" in names


def test_resolve_admin_link_and_bundle(quality_api) -> None:
    client = quality_api["client"]
    tenant = quality_api["tenant"]
    sid = quality_api["sid"]
    message_id = quality_api["message_id"]
    token = quality_api["token"]
    url = f"https://acme.spootnik.ru/admin/sessions?session={sid}&trace={message_id}"

    resolved = client.post(
        "/v1/agent/resolve",
        headers=_headers(token),
        json={"url": url},
    )
    assert resolved.status_code == 200, resolved.text
    assert "no-store" in resolved.headers.get("cache-control", "")
    body = resolved.json()
    assert body["session_id"] == sid
    assert body["message_id"] == message_id
    assert body["message_role"] == "assistant"
    assert body["trace_available"] is True
    assert body["selection"] == "message"
    assert body["bundle_url"] == f"/v1/agent/answers/{sid}/{message_id}/bundle"

    bundle_response = client.get(body["bundle_url"], headers=_headers(token))
    assert bundle_response.status_code == 200, bundle_response.text
    assert "no-store" in bundle_response.headers.get("cache-control", "")
    bundle = bundle_response.json()
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    assert list(Draft202012Validator(schema).iter_errors(bundle)) == []
    assert bundle["source"]["message_id"] == message_id
    assert bundle["question"]["text"] == "Что нельзя есть?"
    assert bundle["answer"]["text"] == "Ответ."
    assert bundle["trace"]["available"] is True
    assert bundle["effective_config"]["route"]["entrypoint"] == "widget"

    events = quality_api["grants"].list_events(tenant_id=tenant.id)
    bundle_event = next(event for event in events if event["path"].endswith("/bundle"))
    assert bundle_event["grant_id"]
    assert str(message_id) in bundle_event["object_ids_json"]


def test_session_only_link_returns_assistant_candidates(quality_api) -> None:
    client = quality_api["client"]
    sid = quality_api["sid"]
    message_id = quality_api["message_id"]
    # A second answer has no trace yet; the caller can choose explicitly.
    _, second_id = quality_api["dialogue"].record_exchange(
        sid,
        tenant_id=quality_api["tenant"].id,
        user_text="Ещё вопрос",
        answer_text="Второй ответ",
        sources=[],
        topic="Питание",
        return_ids=True,
    )
    response = client.post(
        "/v1/agent/resolve",
        headers=_headers(quality_api["token"]),
        json={"url": f"/admin/sessions?session={sid}"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["selection"] == "session_candidates"
    assert body["message_id"] is None
    assert body["latest_assistant_message_id"] == second_id
    candidates = body["assistant_messages"]
    assert [item["message_id"] for item in candidates] == [second_id, message_id]
    assert candidates[0]["trace_available"] is False
    assert candidates[1]["trace_available"] is True


def test_bundle_reports_missing_trace_and_message_role(quality_api) -> None:
    client = quality_api["client"]
    sid = quality_api["sid"]
    token = quality_api["token"]
    _, untraced_id = quality_api["dialogue"].record_exchange(
        sid,
        tenant_id=quality_api["tenant"].id,
        user_text="Без трейса",
        answer_text="Ответ без трейса",
        sources=[],
        topic="Тема",
        return_ids=True,
    )
    missing = client.get(
        f"/v1/agent/answers/{sid}/{untraced_id}/bundle",
        headers=_headers(token),
    )
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "TRACE_NOT_AVAILABLE"
    assert missing.json()["error"]["details"]["trace_available"] is False

    user_id = next(
        message.id
        for message in quality_api["dialogue"].get(sid, tenant_id=quality_api["tenant"].id).messages
        if message.role == "user"
    )
    user_response = client.get(
        f"/v1/agent/answers/{sid}/{user_id}/bundle",
        headers=_headers(token),
    )
    assert user_response.status_code == 404
    assert user_response.json()["error"]["code"] == "MESSAGE_NOT_ASSISTANT"


def test_scope_and_object_constraints_are_enforced(quality_api) -> None:
    client = quality_api["client"]
    tenant = quality_api["tenant"]
    sid = quality_api["sid"]
    message_id = quality_api["message_id"]
    grants = quality_api["grants"]

    propose_only = _token(grants, tenant, scopes=("quality:propose",))
    denied = client.get(
        f"/v1/agent/answers/{sid}/{message_id}/bundle",
        headers=_headers(propose_only),
    )
    assert denied.status_code == 403
    assert denied.json()["error"]["code"] == "SCOPE_DENIED"
    capabilities = client.get("/v1/agent/capabilities", headers=_headers(propose_only))
    assert capabilities.status_code == 200
    assert {tool["name"] for tool in capabilities.json()["tools"]} == {"quality.capabilities"}

    constrained = _token(
        grants,
        tenant,
        constraints={"session_id": sid, "message_id": message_id},
    )
    assert (
        client.get(
            f"/v1/agent/answers/{sid}/{message_id}/bundle",
            headers=_headers(constrained),
        ).status_code
        == 200
    )
    wrong = client.get(
        f"/v1/agent/answers/{sid}/{message_id + 1}/bundle",
        headers=_headers(constrained),
    )
    assert wrong.status_code == 404
    assert wrong.json()["error"]["code"] == "OBJECT_NOT_ALLOWED"

    # With a message constraint, a session-only link can resolve to that message safely.
    resolved = client.post(
        "/v1/agent/resolve",
        headers=_headers(constrained),
        json={"url": f"/admin/sessions?session={sid}"},
    )
    assert resolved.status_code == 200
    assert resolved.json()["message_id"] == message_id

    channel_only = _token(grants, tenant, constraints={"channel": "vk"})
    assert (
        client.get(
            f"/v1/agent/answers/{sid}/{message_id}/bundle",
            headers=_headers(channel_only),
        ).status_code
        == 404
    )
    session_only = client.post(
        "/v1/agent/resolve",
        headers=_headers(channel_only),
        json={"url": f"/admin/sessions?session={sid}"},
    )
    assert session_only.status_code == 200
    assert session_only.json()["assistant_messages"] == []
    assert session_only.json()["latest_assistant_message_id"] is None

    incident_only = _token(grants, tenant, constraints={"incident_id": "qinc_1"})
    blocked_incident = client.get(
        f"/v1/agent/answers/{sid}/{message_id}/bundle",
        headers=_headers(incident_only),
    )
    assert blocked_incident.status_code == 404
    assert blocked_incident.json()["error"]["code"] == "OBJECT_NOT_ALLOWED"


def test_bad_link_is_a_structured_422(quality_api) -> None:
    response = quality_api["client"].post(
        "/v1/agent/resolve",
        headers=_headers(quality_api["token"]),
        json={"url": "/admin/sessions?session=sess-quality-0001&trace=abc"},
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "INVALID_LINK"


def test_unknown_session_and_message_are_structured_404(quality_api) -> None:
    client = quality_api["client"]
    token = quality_api["token"]
    session = client.post(
        "/v1/agent/resolve",
        headers=_headers(token),
        json={"session_id": "missing-session", "message_id": 1},
    )
    assert session.status_code == 404
    assert session.json()["error"]["code"] == "SESSION_NOT_FOUND"

    message = client.get(
        f"/v1/agent/answers/{quality_api['sid']}/999999/bundle",
        headers=_headers(token),
    )
    assert message.status_code == 404
    assert message.json()["error"]["code"] == "MESSAGE_NOT_FOUND"


def _headers_with_host(token: str | None, host: str = "acme.spootnik.ru") -> dict[str, str]:
    headers = {"host": host}
    if token:
        headers["authorization"] = f"Bearer {token}"
    return headers


def _set_session_time(db_path: Path, session_id: str, when: str) -> None:
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "UPDATE chat_sessions SET created_at = ?, updated_at = ? WHERE id = ?",
            (when, when, session_id),
        )


def _make_session(api, session_id: str, when: str, *, tenant=None, channel: str = "widget", text: str = "Вопрос") -> None:
    tenant = tenant or api["tenant"]
    api["dialogue"].record_exchange(
        session_id,
        tenant_id=tenant.id,
        user_text=text,
        answer_text="Ответ.",
        sources=[],
        topic="Тема",
        channel=channel,
    )
    _set_session_time(api["db_path"], session_id, when)


def _sessions_params(**overrides):
    params = {
        "from": "2026-12-14T00:00:00Z",
        "to": "2026-12-18T23:59:59Z",
    }
    params.update(overrides)
    return params


def test_sessions_require_bearer_not_admin_cookie(quality_api) -> None:
    client = quality_api["client"]
    params = _sessions_params()
    assert client.get("/v1/agent/sessions", params=params).status_code == 401

    login = client.post(
        "/v1/admin/login",
        headers={"host": "acme.spootnik.ru"},
        json={"username": "info@acme.org", "password": "secret123"},
    )
    assert login.status_code == 200, login.text
    cookie = login.cookies.get(settings.admin_cookie_name)
    assert cookie
    response = client.get(
        "/v1/agent/sessions",
        params=params,
        headers={**_headers_with_host(None), "cookie": f"{settings.admin_cookie_name}={cookie}"},
    )
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "TOKEN_MISSING"


def test_sessions_period_channel_and_tenant_isolation(quality_api) -> None:
    # Keep the fixture's original session out of the test window.
    _set_session_time(quality_api["db_path"], quality_api["sid"], "2025-01-01T00:00:00+00:00")
    _make_session(quality_api, "sess-period-0001", "2026-12-14T10:00:00+00:00", text="Первый")
    _make_session(quality_api, "sess-period-0002", "2026-12-16T10:00:00+00:00", text="Второй")
    _make_session(quality_api, "sess-period-0003", "2026-12-22T10:00:00+00:00", channel="vk", text="Третий")
    _make_session(quality_api, "sess-period-0004", "2026-12-23T10:00:00+00:00", channel="vk", text="Четвёртый")

    other = quality_api["platform"].register(
        slug="other",
        name="Other",
        email="info@other.org",
        password="secret123",
    )
    other = quality_api["platform"].approve(other.id, prompt_path=str(quality_api["db_path"].parent / "other-prompt.md"))
    _make_session(quality_api, "sess-other-0001", "2026-12-16T11:00:00+00:00", tenant=other, text="Чужой")

    client = quality_api["client"]
    token = quality_api["token"]
    response = client.get(
        "/v1/agent/sessions",
        params=_sessions_params(),
        headers=_headers_with_host(token),
    )
    assert response.status_code == 200, response.text
    assert "no-store" in response.headers.get("cache-control", "")
    body = response.json()
    assert body["from"] == "2026-12-14T00:00:00+00:00"
    assert body["to"] == "2026-12-18T23:59:59+00:00"
    assert [item["session_id"] for item in body["items"]] == ["sess-period-0002", "sess-period-0001"]
    first = body["items"][0]
    assert first["created_at"] == "2026-12-16T10:00:00+00:00"
    assert first["updated_at"] == "2026-12-16T10:00:00+00:00"
    assert first["channels"] == ["widget"]
    assert first["last_channel"] == "widget"
    assert first["message_count"] == 2
    assert first["preview"] == "Второй"

    # An explicit foreign Host must not change the tenant taken from the grant.
    foreign_host = client.get(
        "/v1/agent/sessions",
        params=_sessions_params(),
        headers=_headers_with_host(token, host="other.spootnik.ru"),
    )
    assert foreign_host.status_code == 200
    assert "sess-other-0001" not in {item["session_id"] for item in foreign_host.json()["items"]}

    vk = client.get(
        "/v1/agent/sessions",
        params=_sessions_params(to="2026-12-22T23:59:59Z", channel="vk"),
        headers=_headers_with_host(token),
    )
    assert vk.status_code == 200, vk.text
    assert [item["session_id"] for item in vk.json()["items"]] == ["sess-period-0003"]

    # A tenant-scoped grant must not see another tenant's sessions.
    other_token = _token(quality_api["grants"], other)
    other_response = client.get(
        "/v1/agent/sessions",
        params=_sessions_params(),
        headers=_headers_with_host(other_token, host="acme.spootnik.ru"),
    )
    assert other_response.status_code == 200, other_response.text
    assert [item["session_id"] for item in other_response.json()["items"]] == ["sess-other-0001"]


def test_sessions_pagination_and_limit(quality_api) -> None:
    _set_session_time(quality_api["db_path"], quality_api["sid"], "2025-01-01T00:00:00+00:00")
    for index in range(1, 6):
        _make_session(
            quality_api,
            f"sess-page-000{index}",
            f"2026-12-{13 + index:02d}T10:00:00+00:00",
            text=f"Страница {index}",
        )
    client = quality_api["client"]
    token = quality_api["token"]
    seen: list[str] = []
    cursor = None
    pages = 0
    while True:
        params = _sessions_params(to="2026-12-18T23:59:59Z", limit=2)
        if cursor:
            params["cursor"] = cursor
        response = client.get(
            "/v1/agent/sessions",
            params=params,
            headers=_headers_with_host(token),
        )
        assert response.status_code == 200, response.text
        body = response.json()
        seen.extend(item["session_id"] for item in body["items"])
        assert body["has_more"] == bool(body["next_cursor"])
        cursor = body["next_cursor"]
        pages += 1
        if not cursor:
            break
        assert pages < 10
    assert seen == [
        "sess-page-0005",
        "sess-page-0004",
        "sess-page-0003",
        "sess-page-0002",
        "sess-page-0001",
    ]
    assert pages == 3

    too_many = client.get(
        "/v1/agent/sessions",
        params=_sessions_params(limit=101),
        headers=_headers_with_host(token),
    )
    assert too_many.status_code == 422


def test_sessions_constraints_scope_and_journal(quality_api) -> None:
    _set_session_time(quality_api["db_path"], quality_api["sid"], "2025-01-01T00:00:00+00:00")
    _make_session(quality_api, "sess-grant-0001", "2026-12-16T10:00:00+00:00", channel="vk")
    _make_session(quality_api, "sess-grant-0002", "2026-12-16T11:00:00+00:00", channel="widget")
    client = quality_api["client"]
    tenant = quality_api["tenant"]
    grants = quality_api["grants"]

    propose = _token(grants, tenant, scopes=("quality:propose",))
    denied = client.get(
        "/v1/agent/sessions",
        params=_sessions_params(),
        headers=_headers_with_host(propose),
    )
    assert denied.status_code == 403
    assert denied.json()["error"]["code"] == "SCOPE_DENIED"

    session_scoped = _token(grants, tenant, constraints={"session_id": "sess-grant-0001"})
    constrained = client.get(
        "/v1/agent/sessions",
        params=_sessions_params(),
        headers=_headers_with_host(session_scoped),
    )
    assert constrained.status_code == 404
    assert constrained.json()["error"]["code"] == "OBJECT_NOT_ALLOWED"

    message_scoped = _token(grants, tenant, constraints={"session_id": "sess-grant-0001", "message_id": 1})
    assert client.get(
        "/v1/agent/sessions",
        params=_sessions_params(),
        headers=_headers_with_host(message_scoped),
    ).status_code == 404

    channel_scoped = _token(grants, tenant, constraints={"channel": "vk"})
    default_channel = client.get(
        "/v1/agent/sessions",
        params=_sessions_params(),
        headers=_headers_with_host(channel_scoped),
    )
    assert default_channel.status_code == 200, default_channel.text
    assert {item["session_id"] for item in default_channel.json()["items"]} == {"sess-grant-0001"}
    wrong_channel = client.get(
        "/v1/agent/sessions",
        params=_sessions_params(channel="widget"),
        headers=_headers_with_host(channel_scoped),
    )
    assert wrong_channel.status_code == 404
    assert wrong_channel.json()["error"]["code"] == "OBJECT_NOT_ALLOWED"

    ok = client.get(
        "/v1/agent/sessions",
        params=_sessions_params(),
        headers=_headers_with_host(quality_api["token"]),
    )
    assert ok.status_code == 200
    events = grants.list_events(tenant_id=tenant.id)
    event = next(event for event in events if event["path"] == "/v1/agent/sessions" and event["status_code"] == 200)
    assert event["grant_id"]
    assert event["actor_type"] == "agent"


def test_sessions_validation_errors(quality_api) -> None:
    client = quality_api["client"]
    token = quality_api["token"]
    headers = _headers_with_host(token)

    bad_time = client.get(
        "/v1/agent/sessions",
        params={"from": "вчера", "to": "2026-12-18T23:59:59Z"},
        headers=headers,
    )
    assert bad_time.status_code == 400
    assert bad_time.json()["error"]["code"] == "INVALID_TIME"

    bad_range = client.get(
        "/v1/agent/sessions",
        params={"from": "2026-12-18T00:00:00Z", "to": "2026-12-17T00:00:00Z"},
        headers=headers,
    )
    assert bad_range.status_code == 400
    assert bad_range.json()["error"]["code"] == "INVALID_TIME_RANGE"

    bad_channel = client.get(
        "/v1/agent/sessions",
        params=_sessions_params(channel="telegram"),
        headers=headers,
    )
    assert bad_channel.status_code == 400
    assert bad_channel.json()["error"]["code"] == "INVALID_CHANNEL"

    bad_cursor = client.get(
        "/v1/agent/sessions",
        params=_sessions_params(cursor="not-a-cursor"),
        headers=headers,
    )
    assert bad_cursor.status_code == 400
    assert bad_cursor.json()["error"]["code"] == "INVALID_CURSOR"

    # Date-only to means the whole day.
    _set_session_time(quality_api["db_path"], quality_api["sid"], "2026-12-16T23:30:00+00:00")
    date_only = client.get(
        "/v1/agent/sessions",
        params={"from": "2026-12-16", "to": "2026-12-16"},
        headers=headers,
    )
    assert date_only.status_code == 200, date_only.text
    assert date_only.json()["from"] == "2026-12-16T00:00:00+00:00"
    assert date_only.json()["to"] == "2026-12-16T23:59:59.999999+00:00"
    assert [item["session_id"] for item in date_only.json()["items"]] == [quality_api["sid"]]
