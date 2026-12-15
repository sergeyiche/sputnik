"""Per-account channel credentials, adapters and public links.

A channel account is one transport identity: a MAX bot, a VK community or a
mailbox.  The tenant is a property of the account, so routing never guesses.
Secrets are referenced by ``credentials_ref`` (a JSON file or ``env:PREFIX``)
and are never stored in the platform database.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

from apps.api.app.config import settings
from packages.care.models import ChannelAccount
from packages.messaging.email.adapter import EmailAdapter, MockEmailAdapter
from packages.messaging.max.adapter import MaxBotAdapter, MockMaxAdapter
from packages.messaging.vk.adapter import MockVkAdapter, VkBotAdapter

logger = logging.getLogger(__name__)

_JSON_KEYS = (
    "token",
    "webhook_secret",
    "callback_secret",
    "callback_confirmation",
    "group_id",
    "bot_username",
    "community_name",
    "api_base",
    "api_version",
    "ca_bundle",
    "address",
    "mailbox",
    "imap_host",
    "imap_port",
    "imap_user",
    "imap_password",
    "imap_ssl",
    "smtp_host",
    "smtp_port",
    "smtp_user",
    "smtp_password",
    "smtp_security",
    "from_address",
    "from_name",
    "sent_folder",
)


def _from_env(prefix: str) -> dict[str, str]:
    """Read ``PREFIX_TOKEN`` style variables; ``max``/``vk`` fall back to settings."""
    prefix = prefix.strip().upper()
    data = {key: os.getenv(f"{prefix}_{key.upper()}", "") for key in _JSON_KEYS}
    # MAX business profiles name the token HELP_MAX_BOT_TOKEN, VK communities
    # use HELP_VK_COMMUNITY_TOKEN; both differ from PREFIX_TOKEN.
    data["token"] = (
        data["token"]
        or os.getenv(f"{prefix}_BOT_TOKEN", "")
        or os.getenv(f"{prefix}_COMMUNITY_TOKEN", "")
    )
    if prefix == "MAX":
        data["token"] = data["token"] or settings.max_token
        data["webhook_secret"] = data["webhook_secret"] or settings.max_webhook_secret
        data["bot_username"] = data["bot_username"] or settings.max_bot_username
        data["api_base"] = data["api_base"] or settings.max_api_base
        data["ca_bundle"] = data["ca_bundle"] or settings.max_ca_bundle_file
    elif prefix == "VK":
        data["token"] = data["token"] or settings.vk_community_token
        data["group_id"] = data["group_id"] or settings.vk_group_id
        data["callback_secret"] = data["callback_secret"] or settings.vk_callback_secret
        data["callback_confirmation"] = (
            data["callback_confirmation"] or settings.vk_callback_confirmation
        )
        data["community_name"] = data["community_name"] or settings.vk_community_name
        data["api_base"] = data["api_base"] or settings.vk_api_base
        data["api_version"] = data["api_version"] or settings.vk_api_version
    return data


def _credential_key(name: str) -> str:
    upper = name.strip().upper()
    # Specific suffixes first: _WEBHOOK_SECRET also ends with _SECRET.
    for suffix, key in (
        ("WEBHOOK_SECRET", "webhook_secret"),
        ("CALLBACK_CONFIRMATION", "callback_confirmation"),
        ("CALLBACK_SECRET", "callback_secret"),
        ("COMMUNITY_NAME", "community_name"),
        ("BOT_USERNAME", "bot_username"),
        ("GROUP_ID", "group_id"),
        ("API_VERSION", "api_version"),
        ("API_BASE", "api_base"),
        ("CA_BUNDLE", "ca_bundle"),
        ("TOKEN", "token"),
        ("SECRET", "webhook_secret"),
    ):
        if upper.endswith(suffix):
            return key
    return upper.lower()


def read_credentials_file(path: Path) -> dict[str, str]:
    """Read a JSON or ``.env`` secret file into the canonical key names."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        logger.exception("channel credentials %r could not be read", str(path))
        return {}
    try:
        loaded = json.loads(text)
    except json.JSONDecodeError:
        loaded = None
    if isinstance(loaded, dict):
        return {_credential_key(str(key)): str(value) for key, value in loaded.items() if value}
    data: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        value = value.strip().strip('"').strip("'")
        if value:
            data[_credential_key(name)] = value
    return data


def credentials_for(account: ChannelAccount) -> dict[str, str]:
    """Resolve a channel account's secrets without persisting them."""
    ref = (account.credentials_ref or "").strip()
    data: dict[str, Any] = {}
    if ref.startswith("env:"):
        data = _from_env(ref[4:])
    elif ref:
        path = Path(ref)
        if not path.is_absolute():
            path = Path.cwd() / path
        if path.is_file():
            data = read_credentials_file(path)
    # Non-secret transport settings may live in config_json; env/file wins.
    for key in _JSON_KEYS:
        if not data.get(key) and account.config.get(key):
            data[key] = account.config[key]
    return {key: str(value) for key, value in data.items() if value}


def max_adapter_for(account: ChannelAccount) -> MaxBotAdapter:
    creds = credentials_for(account)
    token = creds.get("token", "")
    if account.mode == "mock" or not token:
        return MockMaxAdapter()
    return MaxBotAdapter(
        token=token,
        api_base=creds.get("api_base") or settings.max_api_base,
        ca_bundle=creds.get("ca_bundle") or settings.max_ca_bundle_file,
    )


def vk_adapter_for(account: ChannelAccount) -> VkBotAdapter:
    creds = credentials_for(account)
    token = creds.get("token", "")
    if account.mode == "mock" or not token:
        return MockVkAdapter()
    return VkBotAdapter(
        token=token,
        group_id=creds.get("group_id", ""),
        api_base=creds.get("api_base") or settings.vk_api_base,
        api_version=creds.get("api_version") or settings.vk_api_version,
    )


def email_adapter_for(account: ChannelAccount):
    creds = credentials_for(account)
    address = (
        creds.get("address")
        or creds.get("mailbox")
        or account.config.get("address")
        or account.key
    ).strip()
    if account.mode == "mock":
        return MockEmailAdapter(address)
    adapter = EmailAdapter(
        address=address,
        smtp_host=creds.get("smtp_host", ""),
        smtp_port=int(creds.get("smtp_port") or 465),
        smtp_username=creds.get("smtp_user", ""),
        smtp_password=creds.get("smtp_password", ""),
        smtp_security=creds.get("smtp_security") or "ssl",
        from_address=creds.get("from_address") or address,
        from_name=creds.get("from_name") or "ИИ-помощник «Спутник»",
        imap_host=creds.get("imap_host", ""),
        imap_port=int(creds.get("imap_port") or 993),
        imap_username=creds.get("imap_user") or creds.get("imap_username") or address,
        imap_password=creds.get("imap_password", ""),
        imap_ssl=(creds.get("imap_ssl", "true").strip().lower() not in {"0", "false", "no"}),
        sent_folder=creds.get("sent_folder") or "Sent",
    )
    if not adapter.configured:
        raise RuntimeError(f"email account {account.key} is not fully configured")
    return adapter


def account_webhook_secret(account: ChannelAccount) -> str:
    return credentials_for(account).get("webhook_secret", "")


def account_callback_secret(account: ChannelAccount) -> str:
    return credentials_for(account).get("callback_secret", "")


def account_confirmation(account: ChannelAccount) -> str:
    return credentials_for(account).get("callback_confirmation", "")


def max_bot_username(account: ChannelAccount) -> str:
    return credentials_for(account).get("bot_username", "").strip().lstrip("@")


def vk_community_name(account: ChannelAccount) -> str:
    return credentials_for(account).get("community_name", "").strip().lstrip("@")


def max_public_link(account: ChannelAccount) -> str:
    username = max_bot_username(account)
    return f"https://max.ru/{username}" if username else ""


def vk_public_link(account: ChannelAccount) -> str:
    name = vk_community_name(account)
    if name:
        return f"https://vk.me/{name}"
    group_id = credentials_for(account).get("group_id", "").strip()
    return f"https://vk.com/write-{group_id}" if group_id else ""


def tenant_links(care, tenant_id: int) -> tuple[str, str]:
    """Public links to a tenant's dedicated MAX/VK bots, if configured."""
    max_account = care.account_for_tenant(tenant_id, "max")
    vk_account = care.account_for_tenant(tenant_id, "vk")
    return (
        max_public_link(max_account) if max_account else "",
        vk_public_link(vk_account) if vk_account else "",
    )
