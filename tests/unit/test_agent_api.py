"""Admin issue and agent exchange for short-lived quality API grants."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from apps.api.app import deps
from apps.api.app.config import settings
from apps.api.app.main import app
from packages.platform.store import PlatformStore


@pytest.fixture()
def agent_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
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
    platform.approve(tenant.id, prompt_path=str(tmp_path / "prompt.md"))
    client = TestClient(app)
    try:
        yield client, tenant
    finally:
        client.close()
        deps.reset_platform_store()


def _login(client: TestClient) -> None:
    response = client.post(
        "/v1/admin/login",
        headers={"host": "acme.spootnik.ru"},
        json={"username": "info@acme.org", "password": "secret123"},
    )
    assert response.status_code == 200, response.text


def _issue(client: TestClient) -> dict:
    response = client.post(
        "/v1/admin/agent-grants",
        headers={"host": "acme.spootnik.ru"},
        json={
            "reason": "Разбор ответа в сессии 123",
            "scopes": ["quality:read"],
            "constraints": {"session_id": "sess-1", "message_id": 10},
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def _exchange(client: TestClient, claim_code: str):
    return client.post(
        "/v1/agent/grants/exchange",
        headers={"host": "testclient"},
        json={"claim_code": claim_code},
    )


def test_grant_endpoints_require_admin(agent_env) -> None:
    client, _ = agent_env
    for method, path in [
        ("get", "/v1/admin/agent-grants"),
        ("post", "/v1/admin/agent-grants"),
        ("delete", "/v1/admin/agent-grants/agr_missing"),
    ]:
        kwargs = {"headers": {"host": "acme.spootnik.ru"}}
        if method == "post":
            kwargs["json"] = {"reason": "x", "scopes": ["quality:read"]}
        response = getattr(client, method)(path, **kwargs)
        assert response.status_code == 401


def test_create_exchange_and_letter_of_the_contract(agent_env) -> None:
    client, tenant = agent_env
    _login(client)
    issued = _issue(client)

    assert issued["status"] == "pending_claim"
    assert issued["claim_code"].startswith("agc_")
    assert issued["claim_ttl_minutes"] == 5
    assert issued["token_ttl_minutes"] == 60
    assert issued["constraints"] == {"session_id": "sess-1", "message_id": 10}
    response = client.post(
        "/v1/admin/agent-grants",
        headers={"host": "acme.spootnik.ru"},
        json={"reason": "Второй доступ", "scopes": ["quality:propose"]},
    )
    assert response.status_code == 201
    assert "no-store" in response.headers.get("cache-control", "")

    listed = client.get("/v1/admin/agent-grants", headers={"host": "acme.spootnik.ru"})
    assert listed.status_code == 200
    payload = listed.json()
    assert len(payload["items"]) == 2
    assert all("claim_code" not in item for item in payload["items"])

    exchanged = _exchange(client, issued["claim_code"])
    assert exchanged.status_code == 200, exchanged.text
    body = exchanged.json()
    assert body["token_type"] == "Bearer"
    assert body["access_token"].startswith("agt_")
    assert body["grant_id"] == issued["id"]
    assert body["tenant"]["slug"] == tenant.slug
    assert body["scopes"] == ["quality:read"]
    assert "no-store" in exchanged.headers.get("cache-control", "")
    expires = datetime.fromisoformat(body["expires_at"].replace("Z", "+00:00"))
    assert expires > datetime.now(UTC) + timedelta(minutes=55)

    assert _exchange(client, issued["claim_code"]).status_code == 409

    # A grant token is not a human admin session.
    anonymous = TestClient(app)
    try:
        assert (
            anonymous.get(
                "/v1/admin/me",
                headers={"host": "acme.spootnik.ru", "authorization": f"Bearer {body['access_token']}"},
            ).status_code
            == 401
        )
    finally:
        anonymous.close()

    # Valid token reaches the agent auth middleware and is logged; unknown path is a 404.
    probe = client.get(
        "/v1/agent/probe",
        headers={"authorization": f"Bearer {body['access_token']}"},
    )
    assert probe.status_code == 404
    events = deps.get_agent_grant_store().list_events(tenant_id=tenant.id)
    assert any(event["grant_id"] == issued["id"] and event["status_code"] == 404 for event in events)
    assert any(event["action"] == "claim_exchange" for event in events)
    assert any(event["action"] == "grant_create" for event in events)


def test_exchange_errors_are_structured(agent_env) -> None:
    client, _ = agent_env
    _login(client)
    issued = _issue(client)

    invalid = _exchange(client, "agc_invalid")
    assert invalid.status_code == 401
    assert invalid.json()["error"]["code"] == "CLAIM_INVALID"

    exchange = _exchange(client, issued["claim_code"])
    assert exchange.status_code == 200
    used = _exchange(client, issued["claim_code"])
    assert used.status_code == 409
    assert used.json()["error"]["code"] == "CLAIM_USED"


def test_revocation_blocks_existing_token_and_admin_role(agent_env) -> None:
    client, _ = agent_env
    _login(client)
    issued = _issue(client)
    exchanged = _exchange(client, issued["claim_code"]).json()
    headers = {"host": "acme.spootnik.ru"}

    assert client.delete(f"/v1/admin/agent-grants/{issued['id']}", headers=headers).status_code == 204
    blocked = client.get(
        "/v1/agent/probe",
        headers={"authorization": f"Bearer {exchanged['access_token']}"},
    )
    assert blocked.status_code == 401
    assert blocked.json()["error"]["code"] == "GRANT_REVOKED"
    assert client.delete(f"/v1/admin/agent-grants/{issued['id']}", headers=headers).status_code == 204
    assert client.delete("/v1/admin/agent-grants/agr_missing", headers=headers).status_code == 404


def test_expired_token_is_rejected_by_middleware(agent_env) -> None:
    client, tenant = agent_env
    store = deps.get_agent_grant_store()
    past = datetime.now(UTC) - timedelta(hours=2)
    issued = store.create_grant(
        tenant_id=tenant.id,
        issued_by="info@acme.org",
        reason="Старый доступ",
        scopes=("quality:read",),
        now=past,
    )
    exchanged = store.exchange_claim(issued.claim_code, now=past + timedelta(minutes=1))

    response = client.get(
        "/v1/agent/probe",
        headers={"authorization": f"Bearer {exchanged.access_token}"},
    )
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "TOKEN_EXPIRED"


def test_validation_and_tenant_guard(agent_env) -> None:
    client, _ = agent_env
    _login(client)
    headers = {"host": "acme.spootnik.ru"}

    invalid_scope = client.post(
        "/v1/admin/agent-grants",
        headers=headers,
        json={"reason": "x", "scopes": ["admin"]},
    )
    assert invalid_scope.status_code == 422
    missing_session = client.post(
        "/v1/admin/agent-grants",
        headers=headers,
        json={"reason": "x", "scopes": ["quality:read"], "constraints": {"message_id": 10}},
    )
    assert missing_session.status_code == 422
    empty_reason = client.post(
        "/v1/admin/agent-grants",
        headers=headers,
        json={"reason": " ", "scopes": ["quality:read"]},
    )
    assert empty_reason.status_code == 422
