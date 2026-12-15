"""Channel secret resolution: .env, JSON and env:PREFIX references."""

from __future__ import annotations

import json
from pathlib import Path

from apps.api.app.channels import credentials_for, read_credentials_file
from packages.care.models import ChannelAccount


def _account(ref: str) -> ChannelAccount:
    return ChannelAccount(
        id=1,
        key="max-help",
        provider="max",
        tenant_id=1,
        owner="platform",
        status="active",
        mode="mock",
        display_name="",
        credentials_ref=ref,
        config={},
        created_at="",
        updated_at="",
    )


def test_env_file_maps_help_max_keys(tmp_path: Path) -> None:
    path = tmp_path / "max-help.env"
    path.write_text(
        "\n".join(
            [
                "HELP_MAX_BOT_TOKEN=tok",
                "HELP_MAX_BOT_USERNAME=id123_bot",
                "HELP_MAX_WEBHOOK_SECRET=sec",
            ]
        ),
        encoding="utf-8",
    )
    assert read_credentials_file(path) == {
        "token": "tok",
        "bot_username": "id123_bot",
        "webhook_secret": "sec",
    }


def test_json_file_keeps_callback_keys(tmp_path: Path) -> None:
    path = tmp_path / "vk.json"
    path.write_text(
        json.dumps({"token": "tok", "callback_secret": "cs", "group_id": "123"}),
        encoding="utf-8",
    )
    assert read_credentials_file(path) == {
        "token": "tok",
        "callback_secret": "cs",
        "group_id": "123",
    }


def test_env_prefix_reads_bot_token_and_username(monkeypatch) -> None:
    monkeypatch.setenv("HELP_MAX_BOT_TOKEN", "tok")
    monkeypatch.setenv("HELP_MAX_BOT_USERNAME", "id123_bot")
    monkeypatch.setenv("HELP_MAX_WEBHOOK_SECRET", "sec")
    data = credentials_for(_account("env:HELP_MAX"))
    assert data["token"] == "tok"
    assert data["bot_username"] == "id123_bot"
    assert data["webhook_secret"] == "sec"


def test_env_prefix_reads_vk_community_token(monkeypatch) -> None:
    monkeypatch.setenv("HELP_VK_COMMUNITY_TOKEN", "vk-token")
    monkeypatch.setenv("HELP_VK_GROUP_ID", "123456")
    monkeypatch.setenv("HELP_VK_COMMUNITY_NAME", "help_community")
    monkeypatch.setenv("HELP_VK_CALLBACK_SECRET", "vk-secret")
    monkeypatch.setenv("HELP_VK_CALLBACK_CONFIRMATION", "vk-confirm")
    data = credentials_for(_account("env:HELP_VK"))
    assert data["token"] == "vk-token"
    assert data["group_id"] == "123456"
    assert data["community_name"] == "help_community"
    assert data["callback_secret"] == "vk-secret"
    assert data["callback_confirmation"] == "vk-confirm"
