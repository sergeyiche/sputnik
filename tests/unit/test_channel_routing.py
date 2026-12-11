"""Per-account channel routing: one bot/community belongs to exactly one tenant."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from apps.api.app import deps
from apps.api.app.config import settings
from apps.api.app.main import app
from packages.care.store import CareStore
from packages.dialogue.store import DialogueStore
from packages.platform.store import PlatformStore


def _secret(path: Path, payload: dict) -> str:
    path.write_text(json.dumps(payload), encoding="utf-8")
    return str(path)


@pytest.fixture()
def channel_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(settings, "platform_db_path", str(tmp_path / "platform.db"))
    monkeypatch.setattr(settings, "data_root", str(tmp_path))
    monkeypatch.setattr(settings, "platform_base_domain", "spootnik.ru")
    monkeypatch.setattr(settings, "care_dev_mode", True)
    monkeypatch.setattr(settings, "care_shadow_mode", False)
    monkeypatch.setattr(settings, "max_mode", "mock")
    monkeypatch.setattr(settings, "vk_mode", "mock")
    deps.reset_platform_store()

    platform = PlatformStore(tmp_path / "platform.db")
    tenants = {}
    for slug in ("alpha", "beta"):
        tenant = platform.register(
            slug=slug,
            name=slug.title(),
            email=f"info@{slug}.org",
            password="secret123",
        )
        platform.approve(tenant.id, prompt_path=str(tmp_path / "prompt.md"))
        tenants[slug] = tenant

    dialogue = DialogueStore(tmp_path / "platform.db")
    care = CareStore(tmp_path / "platform.db")
    care.update_settings(tenants["alpha"].id, enabled=True, shadow_mode=False)
    care.update_settings(tenants["beta"].id, enabled=True, shadow_mode=False)

    accounts = {}
    accounts["max-alpha"] = care.create_account(
        key="max-alpha",
        provider="max",
        tenant_id=tenants["alpha"].id,
        status="active",
        mode="mock",
        credentials_ref=_secret(
            tmp_path / "max-alpha.json",
            {"token": "max-alpha-token", "webhook_secret": "max-alpha-secret", "bot_username": "alpha_bot"},
        ),
        config={"bot_username": "alpha_bot"},
    )
    accounts["max-beta"] = care.create_account(
        key="max-beta",
        provider="max",
        tenant_id=tenants["beta"].id,
        status="active",
        mode="mock",
        credentials_ref=_secret(
            tmp_path / "max-beta.json",
            {"token": "max-beta-token", "webhook_secret": "max-beta-secret", "bot_username": "beta_bot"},
        ),
        config={"bot_username": "beta_bot"},
    )
    accounts["vk-alpha"] = care.create_account(
        key="vk-alpha",
        provider="vk",
        tenant_id=tenants["alpha"].id,
        status="active",
        mode="mock",
        credentials_ref=_secret(
            tmp_path / "vk-alpha.json",
            {
                "token": "vk-alpha-token",
                "callback_secret": "vk-alpha-secret",
                "callback_confirmation": "vk-alpha-confirm",
                "group_id": "111",
                "community_name": "alpha",
            },
        ),
        config={"group_id": "111", "community_name": "alpha"},
    )
    for account in accounts.values():
        care.create_tenant_channel(
            tenant_id=account.tenant_id,
            account_id=account.id,
            channel=account.provider,
            address=account.key,
            enabled=True,
        )
    try:
        yield TestClient(app), tenants, accounts, dialogue, care
    finally:
        deps.reset_platform_store()


def _max_start(client: TestClient, account_key: str, secret: str, user_id: str = "20"):
    return client.post(
        f"/v1/care/webhooks/{account_key}/max",
        headers={"X-Max-Bot-Api-Secret": secret},
        json={
            "update_type": "bot_started",
            "chat_id": 10,
            "user": {"user_id": user_id, "name": "Гость"},
        },
    )


def test_max_webhook_routes_each_account_to_its_tenant(channel_env) -> None:
    client, tenants, accounts, _, care = channel_env
    for slug, secret in (("alpha", "max-alpha-secret"), ("beta", "max-beta-secret")):
        response = _max_start(client, f"max-{slug}", secret)
        assert response.status_code == 200, response.text

    alpha_thread = care.thread_by_external(
        tenant_id=tenants["alpha"].id,
        channel="max",
        external_id="20",
        account_id=accounts["max-alpha"].id,
    )
    beta_thread = care.thread_by_external(
        tenant_id=tenants["beta"].id,
        channel="max",
        external_id="20",
        account_id=accounts["max-beta"].id,
    )
    assert alpha_thread is not None
    assert beta_thread is not None
    assert alpha_thread.tenant_id == tenants["alpha"].id
    assert beta_thread.tenant_id == tenants["beta"].id
    assert alpha_thread.id != beta_thread.id
    assert alpha_thread.dialogue_session_id != beta_thread.dialogue_session_id


def test_legacy_webhook_fails_closed_when_two_accounts_exist(channel_env) -> None:
    client, *_ = channel_env
    response = client.post(
        "/v1/care/webhooks/max",
        headers={"X-Max-Bot-Api-Secret": "max-alpha-secret"},
        json={"update_type": "bot_started", "chat_id": 10, "user": {"user_id": 20}},
    )
    assert response.status_code == 404
    assert "account_key" in response.text


def test_max_webhook_rejects_wrong_account_secret(channel_env) -> None:
    client, _, accounts, _, care = channel_env
    care.update_account(accounts["max-alpha"].id, mode="live")
    response = client.post(
        "/v1/care/webhooks/max-alpha/max",
        headers={"X-Max-Bot-Api-Secret": "wrong"},
        json={"update_type": "unknown"},
    )
    assert response.status_code == 403


def test_link_token_from_another_account_is_rejected(channel_env) -> None:
    client, tenants, accounts, _, care = channel_env
    profile = care.create_profile(tenants["alpha"].id, name="Анна")
    token = care.create_link_token(
        tenant_id=tenants["alpha"].id,
        profile_id=profile.id,
        channel="max",
        account_id=accounts["max-alpha"].id,
    )
    response = client.post(
        "/v1/care/webhooks/max-beta/max",
        headers={"X-Max-Bot-Api-Secret": "max-beta-secret"},
        json={
            "update_type": "bot_started",
            "chat_id": 11,
            "user": {"user_id": "30", "name": "Анна"},
            "payload": token,
        },
    )
    assert response.status_code == 200
    assert (
        care.thread_by_external(
            tenant_id=tenants["beta"].id,
            channel="max",
            external_id="30",
            account_id=accounts["max-beta"].id,
        )
        is None
    )


def test_vk_group_mismatch_does_not_create_thread(channel_env) -> None:
    client, tenants, accounts, _, care = channel_env
    care.update_account(accounts["vk-alpha"].id, mode="live")
    payload = {
        "type": "message_new",
        "event_id": "vk-wrong-group-1",
        "group_id": "999",
        "secret": "vk-alpha-secret",
        "object": {
            "message": {
                "from_id": 42,
                "peer_id": 42,
                "id": 7,
                "text": "Привет",
                "date": 1790000000,
            }
        },
    }
    response = client.post("/v1/care/webhooks/vk-alpha/vk", json=payload)
    assert response.status_code == 200
    assert (
        care.thread_by_external(
            tenant_id=tenants["alpha"].id,
            channel="vk",
            external_id="42",
            account_id=accounts["vk-alpha"].id,
        )
        is None
    )


def test_account_registry_is_scoped_by_tenant_and_provider(channel_env) -> None:
    _, tenants, accounts, _, care = channel_env
    assert [item.key for item in care.list_accounts(tenant_id=tenants["alpha"].id)] == [
        "max-alpha",
        "vk-alpha",
    ]
    assert care.account_for_tenant(tenants["beta"].id, "max").key == "max-beta"
    assert care.account_for_tenant(tenants["beta"].id, "vk") is None


def test_legacy_thread_is_adopted_by_its_account(channel_env, monkeypatch) -> None:
    from apps.api.app.api.routes import care as care_module

    client, tenants, accounts, _, care = channel_env
    monkeypatch.setattr(care_module, "_answer_max", lambda *args, **kwargs: None)
    profile = care.create_profile(tenants["alpha"].id, name="Анна")
    care.upsert_thread(
        tenant_id=tenants["alpha"].id,
        profile_id=profile.id,
        channel="max",
        external_id="50",
        external_chat_id="50",
        dialogue_session_id="legacy-session-50",
        account_id=0,
    )
    response = client.post(
        "/v1/care/webhooks/max-alpha/max",
        headers={"X-Max-Bot-Api-Secret": "max-alpha-secret"},
        json={
            "update_type": "message_created",
            "chat_id": 50,
            "message": {
                "sender": {"user_id": 50},
                "recipient": {"chat_id": 50},
                "body": {"mid": "legacy-mid-1", "text": "Привет"},
            },
        },
    )
    assert response.status_code == 200, response.text
    thread = care.thread_by_external(
        tenant_id=tenants["alpha"].id,
        channel="max",
        external_id="50",
        account_id=accounts["max-alpha"].id,
    )
    assert thread is not None
    assert thread.account_id == accounts["max-alpha"].id


def test_disabled_tenant_channel_returns_404(channel_env) -> None:
    client, _, accounts, _, care = channel_env
    channel = care.get_tenant_channel(accounts["max-alpha"].id)
    assert channel is not None
    care.update_tenant_channel(channel.id, enabled=False)
    response = _max_start(client, "max-alpha", "max-alpha-secret")
    assert response.status_code == 404
