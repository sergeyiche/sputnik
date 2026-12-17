"""Agent grant lifecycle: one-time claim, 60-minute token, hashes and audit."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from packages.platform.store import PlatformStore
from apps.api.app.agent_auth import require_agent_object, require_agent_scope
from apps.api.app.agent_errors import AgentApiError
from packages.security.agent_grants import (
    AgentGrantStore,
    ClaimExpiredError,
    ClaimUsedError,
    GrantRevokedError,
    InvalidClaimError,
    InvalidConstraintsError,
    InvalidScopeError,
    TokenExpiredError,
    TokenInvalidError,
    TOKEN_TTL,
)

T0 = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)


@pytest.fixture()
def stores(tmp_path: Path):
    db = tmp_path / "platform.db"
    platform = PlatformStore(db)
    tenant = platform.register(
        slug="acme",
        name="Acme",
        email="info@acme.org",
        password="secret123",
    )
    platform.approve(tenant.id, prompt_path=str(tmp_path / "prompt.md"))
    grants = AgentGrantStore(db)
    return platform, grants, tenant


def _issue(store: AgentGrantStore, tenant_id: int, **kwargs):
    defaults = {
        "tenant_id": tenant_id,
        "issued_by": "info@acme.org",
        "reason": "Разбор ответа",
        "scopes": ("quality:read",),
        "now": T0,
    }
    defaults.update(kwargs)
    return store.create_grant(**defaults)


def test_claim_exchange_and_token_expiry(stores) -> None:
    _, store, tenant = stores
    issued = _issue(store, tenant.id)
    grant = issued.grant

    assert issued.claim_code.startswith("agc_")
    assert grant.status_at(T0) == "pending_claim"
    assert grant.token_expires_at is None
    assert grant.scopes == ("quality:read",)

    exchanged = store.exchange_claim(issued.claim_code, now=T0 + timedelta(minutes=1))
    assert exchanged.access_token.startswith("agt_")
    assert exchanged.grant.token_expires_at == T0 + timedelta(minutes=1) + TOKEN_TTL
    assert exchanged.grant.status_at(T0 + timedelta(minutes=2)) == "active"

    resolved = store.resolve_token(exchanged.access_token, now=T0 + timedelta(minutes=2))
    assert resolved.id == grant.id
    assert resolved.constraints == {}

    with pytest.raises(TokenExpiredError):
        store.resolve_token(exchanged.access_token, now=T0 + timedelta(minutes=62))


def test_claim_is_single_use_and_has_a_short_ttl(stores) -> None:
    _, store, tenant = stores
    issued = _issue(store, tenant.id)
    store.exchange_claim(issued.claim_code, now=T0 + timedelta(minutes=1))
    with pytest.raises(ClaimUsedError):
        store.exchange_claim(issued.claim_code, now=T0 + timedelta(minutes=2))

    expired = _issue(store, tenant.id)
    with pytest.raises(ClaimExpiredError):
        store.exchange_claim(expired.claim_code, now=T0 + timedelta(minutes=5, seconds=1))


def test_unknown_claim_and_token_are_rejected(stores) -> None:
    _, store, tenant = stores
    with pytest.raises(InvalidClaimError):
        store.exchange_claim("agc_nope", now=T0)
    with pytest.raises(TokenInvalidError):
        store.resolve_token("agt_nope", now=T0)

    issued = _issue(store, tenant.id)
    # A claim code is not a token until it is exchanged.
    with pytest.raises(TokenInvalidError):
        store.resolve_token(issued.claim_code, now=T0)


def test_revocation_applies_to_claim_and_token(stores) -> None:
    _, store, tenant = stores
    pending = _issue(store, tenant.id)
    assert store.revoke_grant(tenant.id, pending.grant.id, now=T0 + timedelta(seconds=1)) is True
    assert pending.grant.status_at(T0 + timedelta(seconds=2)) == "pending_claim"
    current = store.get_grant(tenant.id, pending.grant.id)
    assert current is not None and current.status_at(T0 + timedelta(seconds=2)) == "revoked"
    with pytest.raises(GrantRevokedError):
        store.exchange_claim(pending.claim_code, now=T0 + timedelta(seconds=3))

    active = _issue(store, tenant.id)
    exchanged = store.exchange_claim(active.claim_code, now=T0 + timedelta(minutes=1))
    assert store.revoke_grant(tenant.id, active.grant.id, now=T0 + timedelta(minutes=2)) is True
    with pytest.raises(GrantRevokedError):
        store.resolve_token(exchanged.access_token, now=T0 + timedelta(minutes=3))


def test_plaintext_claim_and_token_are_not_stored(stores) -> None:
    _, store, tenant = stores
    issued = _issue(store, tenant.id)
    exchanged = store.exchange_claim(issued.claim_code, now=T0 + timedelta(minutes=1))

    conn = sqlite3.connect(store._path)
    rows = conn.execute("SELECT * FROM agent_grants").fetchall()
    conn.close()
    blob = " ".join(str(value) for row in rows for value in row)
    assert issued.claim_code not in blob
    assert exchanged.access_token not in blob
    assert "agc_" not in blob
    assert "agt_" not in blob


def test_scopes_constraints_and_tenant_isolation(stores) -> None:
    platform, store, tenant = stores
    with pytest.raises(InvalidScopeError):
        _issue(store, tenant.id, scopes=("quality:read", "unknown"))
    with pytest.raises(InvalidConstraintsError):
        _issue(store, tenant.id, constraints={"message_id": 10})

    issued = _issue(
        store,
        tenant.id,
        scopes=("quality:read", "quality:propose"),
        constraints={"session_id": "sess-1", "message_id": 10, "channel": "vk"},
    )
    assert issued.grant.constraints["message_id"] == 10
    assert issued.grant.has_scope("quality:propose")
    assert not issued.grant.has_scope("quality:evaluate")

    second = platform.register(
        slug="other",
        name="Other",
        email="info@other.org",
        password="secret123",
    )
    platform.approve(second.id, prompt_path=str(Path(store._path).parent / "prompt2.md"))
    assert store.list_grants(second.id) == []
    assert store.revoke_grant(second.id, issued.grant.id) is False

    other = _issue(store, second.id)
    # The same random claim/token is not expected, but the store must keep both tenants separate.
    assert other.grant.id != issued.grant.id
    assert {item.id for item in store.list_grants(tenant.id)} == {issued.grant.id}


def test_events_record_what_and_who_without_secrets(stores) -> None:
    _, store, tenant = stores
    issued = _issue(store, tenant.id)
    exchanged = store.exchange_claim(issued.claim_code, now=T0 + timedelta(minutes=1))
    store.record_event(
        tenant_id=tenant.id,
        grant_id=issued.grant.id,
        actor_type="agent",
        actor_id=issued.grant.id,
        action="api_call",
        method="GET",
        path="/v1/agent/answers/sess-1/10/bundle",
        status_code=200,
        object_ids=[10, "sess-1"],
        ip="127.0.0.1",
        user_agent="dsh",
        now=T0 + timedelta(minutes=2),
    )
    store.record_event(
        tenant_id=tenant.id,
        grant_id=issued.grant.id,
        actor_type="admin",
        actor_id="info@acme.org",
        action="grant_revoke",
        method="DELETE",
        path=f"/v1/admin/agent-grants/{issued.grant.id}",
        status_code=204,
        now=T0 + timedelta(minutes=3),
    )

    events = store.list_events(tenant_id=tenant.id)
    assert [event["action"] for event in events] == ["grant_revoke", "api_call"]
    api_event = events[1]
    assert api_event["grant_id"] == issued.grant.id
    assert api_event["actor_type"] == "agent"
    assert api_event["path"].endswith("/bundle")
    assert "10" in api_event["object_ids_json"]
    assert issued.claim_code not in str(api_event)
    assert exchanged.access_token not in str(api_event)


def test_list_reports_statuses(stores) -> None:
    _, store, tenant = stores
    pending = _issue(store, tenant.id)
    exchanged = store.exchange_claim(pending.claim_code, now=T0 + timedelta(minutes=1))
    revoked = _issue(store, tenant.id)
    store.revoke_grant(tenant.id, revoked.grant.id, now=T0 + timedelta(seconds=1))

    statuses = {item.id: item.status_at(T0 + timedelta(minutes=2)) for item in store.list_grants(tenant.id)}
    assert statuses[pending.grant.id] == "active"
    assert statuses[revoked.grant.id] == "revoked"
    assert exchanged.grant.id == pending.grant.id


def test_scope_and_object_guards_are_usable_by_routes(stores) -> None:
    _, store, tenant = stores
    issued = _issue(
        store,
        tenant.id,
        scopes=("quality:read",),
        constraints={"session_id": "sess-1", "message_id": 10, "channel": "vk"},
    )
    grant = issued.grant
    assert require_agent_scope(grant, "quality:read") is grant
    with pytest.raises(AgentApiError) as scope_error:
        require_agent_scope(grant, "quality:propose")
    assert scope_error.value.code == "SCOPE_DENIED"
    assert scope_error.value.status_code == 403

    require_agent_object(grant, session_id="sess-1", message_id=10, channel="vk")
    with pytest.raises(AgentApiError) as object_error:
        require_agent_object(grant, session_id="sess-1", message_id=11, channel="vk")
    assert object_error.value.code == "OBJECT_NOT_ALLOWED"
    assert object_error.value.status_code == 404
