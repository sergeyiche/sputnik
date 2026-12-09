"""Admin sessions expose channel and delivery status; care settings are editable."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from apps.api.app import deps
from apps.api.app.config import settings
from apps.api.app.main import app
from packages.care.store import CareStore
from packages.dialogue.store import DialogueStore
from packages.platform.store import PlatformStore


@pytest.fixture()
def admin_care_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(settings, "platform_db_path", str(tmp_path / "platform.db"))
    monkeypatch.setattr(settings, "data_root", str(tmp_path))
    monkeypatch.setattr(settings, "platform_base_domain", "spootnik.ru")
    deps.reset_platform_store()
    platform = PlatformStore(tmp_path / "platform.db")
    tenant = platform.register(slug="acme", name="Acme", email="info@acme.org", password="secret123")
    platform.approve(tenant.id, prompt_path=str(tmp_path / "prompt.md"))
    dialogue = DialogueStore(tmp_path / "platform.db")
    care = CareStore(tmp_path / "platform.db")
    try:
        client = TestClient(app)
        login = client.post(
            "/v1/admin/login",
            headers={"host": "acme.spootnik.ru"},
            json={"username": "info@acme.org", "password": "secret123"},
        )
        assert login.status_code == 200, login.text
        yield client, tenant, dialogue, care
    finally:
        deps.reset_platform_store()


def test_sessions_show_channels_and_delivery(admin_care_client) -> None:
    client, tenant, dialogue, care = admin_care_client
    sid = dialogue.record_exchange(
        "sess-admin-care-0001",
        tenant_id=tenant.id,
        user_text="Вопрос из виджета",
        answer_text="Ответ",
        sources=[],
        topic="Вопрос",
    )
    max_id = dialogue.record_assistant_message(
        sid,
        tenant_id=tenant.id,
        text="Сообщение из MAX",
        channel="max",
    )
    care.record_message(
        tenant_id=tenant.id,
        session_id=sid,
        channel="max",
        direction="outbound",
        text="Сообщение из MAX",
        kind="outreach",
        status="failed",
        dialogue_message_id=max_id,
        error="MAX 403",
    )

    listing = client.get("/v1/admin/sessions", headers={"host": "acme.spootnik.ru"})
    assert listing.status_code == 200, listing.text
    item = listing.json()["items"][0]
    assert item["channels"] == ["widget", "max"]
    assert item["last_channel"] == "max"
    assert item["delivery"]["failed_count"] == 1

    filtered = client.get("/v1/admin/sessions?channel=max", headers={"host": "acme.spootnik.ru"})
    assert [row["session_id"] for row in filtered.json()["items"]] == [sid]

    transcript = client.get(f"/v1/admin/sessions/{sid}", headers={"host": "acme.spootnik.ru"})
    assert transcript.status_code == 200, transcript.text
    data = transcript.json()
    assert data["channels"] == ["widget", "max"]
    assert data["profile_id"] is None
    last = data["messages"][-1]
    assert last["channel"] == "max"
    assert last["delivery"]["status"] == "failed"
    assert last["delivery"]["error"] == "MAX 403"
    assert last["delivery"]["kind"] == "outreach"


def test_care_settings_intro_text(admin_care_client) -> None:
    client, _, _, _ = admin_care_client
    headers = {"host": "acme.spootnik.ru"}
    current = client.get("/v1/admin/care/settings", headers=headers)
    assert current.status_code == 200, current.text
    assert "Спутник" in current.json()["intro_text"]

    updated = client.patch(
        "/v1/admin/care/settings",
        headers=headers,
        json={"intro_text": "ИИ-помощник «Спутник» Фонда", "enabled": True},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["intro_text"] == "ИИ-помощник «Спутник» Фонда"
    assert updated.json()["enabled"] is True


def test_care_profiles_list_and_detail(admin_care_client) -> None:
    client, tenant, _, care = admin_care_client
    profile = care.create_profile(tenant.id, name="Анна", role="caregiver")
    care.upsert_contact(
        profile.id,
        tenant_id=tenant.id,
        channel="phone",
        value="+79991234567",
        normalized="+79991234567",
        source="widget_10m",
    )
    care.upsert_contact(
        profile.id,
        tenant_id=tenant.id,
        channel="email",
        value="anna@example.org",
        normalized="anna@example.org",
        source="widget_10m",
    )
    care.add_consent(
        profile.id,
        tenant_id=tenant.id,
        scope="profile_storage",
        granted=True,
        text_version="care-v1",
        source="widget_10m",
    )
    care.add_consent(
        profile.id,
        tenant_id=tenant.id,
        scope="care_messaging",
        channel="sms",
        granted=True,
        text_version="care-v1",
        source="widget_10m",
    )
    care.link_session(profile.id, "sess-profile-1", tenant_id=tenant.id, linked_by="test")
    headers = {"host": "acme.spootnik.ru"}
    listing = client.get("/v1/admin/care/profiles", headers=headers)
    assert listing.status_code == 200, listing.text
    data = listing.json()
    assert data["total"] == 1
    item = data["items"][0]
    assert item["name"] == "Анна"
    assert item["channels"] == ["phone", "email"]
    assert item["consent_state"]["profile_storage"] is True
    assert item["consent_state"]["care_messaging"]["sms"] is True
    assert item["contacts"][0]["value"] != "+79991234567"
    assert "***" in item["contacts"][0]["value"]

    detail = client.get(f"/v1/admin/care/profiles/{profile.id}", headers=headers)
    assert detail.status_code == 200, detail.text
    body = detail.json()
    assert body["contacts"][0]["value"] == "+79991234567"
    assert len(body["consents"]) == 2
    assert body["sessions"][0]["session_id"] == "sess-profile-1"


def test_care_settings_welcome_text(admin_care_client) -> None:
    client, _, _, _ = admin_care_client
    headers = {"host": "acme.spootnik.ru"}
    current = client.get("/v1/admin/care/settings", headers=headers)
    assert current.status_code == 200, current.text
    assert "{intro}" in current.json()["welcome_text"]

    text = "{intro}. Добро пожаловать! Напишите вопрос — я рядом."
    updated = client.patch(
        "/v1/admin/care/settings",
        headers=headers,
        json={"welcome_text": text},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["welcome_text"] == text
