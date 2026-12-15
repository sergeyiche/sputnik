"""One-time channel bootstrap for existing deployments and the help tenant.

The old MAX/VK code delivered messages by a single global account.  After the
per-account refactor the compatibility webhook routes still work only while one
account per provider exists, so on first boot we register the legacy env account
for ``CARE_DEFAULT_TENANT_SLUG`` (or ``CARE_LEGACY_TENANT_SLUG``) and backfill
old threads.  When ``CARE_CHANNELS_BOOTSTRAP=true`` we also register the help
tenant's MAX/VK accounts from ``HELP_*`` env, its care settings and onboarding
skill.  Existing accounts/settings are never overwritten.
"""

from __future__ import annotations

import logging
import os

from apps.api.app.config import settings
from apps.api.app.deps import get_care_store, get_platform_store
from packages.skills.seeds import HELP_WORKFLOW_SKILLS

logger = logging.getLogger(__name__)

HELP_INTRO = (
    "ИИ-помощник «Спутник» — отвечаю на вопросы о платформе "
    "и помогаю с настройкой ассистента."
)
HELP_WELCOME = (
    "{intro}. Готово, теперь я на связи. Могу рассказать о платформе, "
    "ответить на вопрос или помочь с промптом, базой знаний и навыками. "
    "Если не хотите получать сообщения — напишите «стоп»."
)


def _mode(explicit: str, global_mode: str) -> str:
    value = (explicit or global_mode or "mock").strip().lower()
    return "mock" if value in {"mock", "off", ""} else "live"


def _ensure_account(
    care,
    tenant,
    *,
    provider: str,
    key: str,
    mode: str,
    credentials_ref: str,
    config: dict,
    address: str,
):
    accounts = care.list_accounts(tenant_id=tenant.id, provider=provider)
    if accounts:
        account = accounts[0]
    else:
        account = care.create_account(
            key=key,
            provider=provider,
            tenant_id=tenant.id,
            owner="platform",
            status="active",
            mode=mode,
            display_name=tenant.name,
            credentials_ref=credentials_ref,
            config=config,
        )
    channel = care.get_tenant_channel(account.id)
    if channel is None:
        care.create_tenant_channel(
            tenant_id=tenant.id,
            account_id=account.id,
            channel=provider,
            address=address,
            enabled=True,
        )
    care.assign_unbound_records(tenant.id, provider, account.id)
    return account


def bootstrap_channel_accounts() -> None:
    platform = get_platform_store()
    care = get_care_store()

    legacy_slug = (
        settings.care_legacy_tenant_slug
        or os.getenv("CARE_LEGACY_TENANT_SLUG", "")
        or os.getenv("CARE_DEFAULT_TENANT_SLUG", "")
    ).strip()
    if legacy_slug:
        tenant = platform.get_by_slug(legacy_slug)
        if tenant is not None and tenant.status == "active":
            if settings.max_token and settings.max_mode != "off":
                _ensure_account(
                    care,
                    tenant,
                    provider="max",
                    key=f"max-{tenant.slug}",
                    mode=_mode("", settings.max_mode),
                    credentials_ref="env:MAX",
                    config={"bot_username": settings.max_bot_username},
                    address=settings.max_bot_username,
                )
            if settings.vk_community_token.strip() and settings.vk_mode != "off":
                _ensure_account(
                    care,
                    tenant,
                    provider="vk",
                    key=f"vk-{tenant.slug}",
                    mode=_mode("", settings.vk_mode),
                    credentials_ref="env:VK",
                    config={
                        "group_id": settings.vk_group_id,
                        "community_name": settings.vk_community_name,
                    },
                    address=settings.vk_community_name,
                )

    if not settings.care_channels_bootstrap:
        return
    help_tenant = platform.get_by_slug("help")
    if help_tenant is None or help_tenant.status != "active":
        return

    if os.getenv("HELP_MAX_BOT_TOKEN", "").strip():
        _ensure_account(
            care,
            help_tenant,
            provider="max",
            key="max-help",
            mode=_mode(os.getenv("HELP_MAX_MODE", ""), settings.max_mode),
            credentials_ref="env:HELP_MAX",
            config={"bot_username": os.getenv("HELP_MAX_BOT_USERNAME", "").strip()},
            address=os.getenv("HELP_MAX_BOT_USERNAME", "").strip(),
        )
    if os.getenv("HELP_VK_COMMUNITY_TOKEN", "").strip():
        _ensure_account(
            care,
            help_tenant,
            provider="vk",
            key="vk-help",
            mode=_mode(os.getenv("HELP_VK_MODE", ""), settings.vk_mode),
            credentials_ref="env:HELP_VK",
            config={
                "group_id": os.getenv("HELP_VK_GROUP_ID", "").strip(),
                "community_name": os.getenv("HELP_VK_COMMUNITY_NAME", "").strip(),
            },
            address=os.getenv("HELP_VK_COMMUNITY_NAME", "").strip(),
        )

    if not care.has_settings(help_tenant.id):
        care.update_settings(
            help_tenant.id,
            enabled=True,
            shadow_mode=False,
            intro_text=HELP_INTRO,
            welcome_text=HELP_WELCOME,
        )
        logger.info("help care settings created")
    if not any(skill.name == "contact-request" for skill in platform.list_skills(help_tenant.id)):
        platform.create_skill(help_tenant.id, HELP_WORKFLOW_SKILLS[0])
        logger.info("help onboarding skill created")
