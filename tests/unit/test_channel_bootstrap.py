"""Startup bootstrap for legacy and help channel accounts."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from apps.api.app import bootstrap
from apps.api.app.config import settings
from packages.care.store import CareStore
from packages.platform.store import PlatformStore


def test_bootstrap_legacy_and_help_channels(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    platform = PlatformStore(tmp_path / "platform.db")
    parkinson = platform.register(
        slug="parkinson", name="Parkinson", email="p@example.org", password="secret123"
    )
    platform.approve(parkinson.id, prompt_path=str(tmp_path / "prompt.md"))
    with platform._session() as conn:
        cursor = conn.execute(
            """
            INSERT INTO tenants (slug, name, status, collection_name, prompt_path, created_at)
            VALUES (?, ?, 'active', ?, ?, ?)
            """,
            ("help", "Спутник", "tenant_help", "", datetime.now(UTC).isoformat()),
        )
        help_id = int(cursor.lastrowid)
        conn.execute(
            "INSERT INTO users (tenant_id, email, password_hash, created_at) VALUES (?, ?, ?, ?)",
            (help_id, "h@example.org", "x", datetime.now(UTC).isoformat()),
        )
    help_tenant = platform.get_by_id(help_id)
    care = CareStore(tmp_path / "platform.db")
    profile = care.create_profile(parkinson.id, name="Анна")
    care.upsert_thread(
        tenant_id=parkinson.id,
        profile_id=profile.id,
        channel="vk",
        external_id="42",
        external_chat_id="42",
        dialogue_session_id="legacy-vk",
        account_id=0,
    )
    monkeypatch.setattr(settings, "care_legacy_tenant_slug", "parkinson")
    monkeypatch.setattr(settings, "care_channels_bootstrap", True)
    monkeypatch.setattr(settings, "max_bot_token", "max-token")
    monkeypatch.setattr(settings, "max_mode", "webhook")
    monkeypatch.setattr(settings, "max_bot_username", "parkinson_bot")
    monkeypatch.setattr(settings, "vk_community_token", "vk-token")
    monkeypatch.setattr(settings, "vk_mode", "callback")
    monkeypatch.setattr(settings, "vk_group_id", "123")
    monkeypatch.setattr(settings, "vk_community_name", "parkinson_community")
    for key, value in {
        "HELP_MAX_BOT_TOKEN": "help-max-token",
        "HELP_MAX_BOT_USERNAME": "help_bot",
        "HELP_MAX_MODE": "live",
        "HELP_VK_COMMUNITY_TOKEN": "help-vk-token",
        "HELP_VK_GROUP_ID": "456",
        "HELP_VK_COMMUNITY_NAME": "help_community",
        "HELP_VK_MODE": "live",
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(bootstrap, "get_platform_store", lambda: platform)
    monkeypatch.setattr(bootstrap, "get_care_store", lambda: care)

    bootstrap.bootstrap_channel_accounts()

    parkinson_max = care.account_for_tenant(parkinson.id, "max")
    parkinson_vk = care.account_for_tenant(parkinson.id, "vk")
    help_max = care.account_for_tenant(help_tenant.id, "max")
    help_vk = care.account_for_tenant(help_tenant.id, "vk")
    assert parkinson_max is not None and parkinson_max.mode == "live"
    assert parkinson_vk is not None and parkinson_vk.mode == "live"
    assert help_max is not None and help_max.mode == "live"
    assert help_vk is not None and help_vk.mode == "live"
    thread = care.thread_by_external(
        tenant_id=parkinson.id, channel="vk", external_id="42", account_id=parkinson_vk.id
    )
    assert thread is not None
    assert any(skill.name == "contact-request" for skill in platform.list_skills(help_tenant.id))
    assert care.has_settings(help_tenant.id)
    assert care.settings_for(help_tenant.id).enabled is True
