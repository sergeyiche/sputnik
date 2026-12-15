#!/usr/bin/env python3
"""Register legacy MAX/VK accounts and backfill account_id on care rows.

Until the operator console exists, this is the manual provisioning step for a
dedicated channel.  It never prints secrets: credentials live behind
``credentials_ref`` (``env:MAX``/``env:VK`` or a JSON file in ``.secrets/``).

Examples:

    # parkinson: current env MAX bot and the fondparkinson VK community
    .venv/bin/python scripts/seed_channels.py --tenant parkinson --backfill

    # help: token/username are in .env as HELP_MAX_BOT_TOKEN / HELP_MAX_BOT_USERNAME
    .venv/bin/python scripts/seed_channels.py --tenant help --providers max \
        --max-key max-help --max-credentials-ref env:HELP_MAX --mode mock

Run with ``--dry-run`` first to see the plan.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")

from apps.api.app.channels import read_credentials_file  # noqa: E402
from apps.api.app.config import settings  # noqa: E402
from packages.care.store import CareStore  # noqa: E402
from packages.platform.store import PlatformStore  # noqa: E402


def _mode(value: str) -> str:
    return "mock" if value.strip().lower() in {"mock", ""} else "live"


def _split(value: str) -> list[str]:
    return [item.strip().lower() for item in value.split(",") if item.strip()]


def _credential_value(ref: str, key: str) -> str:
    """Best-effort address hint from a JSON/.env credentials file."""
    if not ref or ref.startswith("env:"):
        return ""
    path = Path(ref)
    if not path.is_absolute():
        path = ROOT / path
    return read_credentials_file(path).get(key, "")


def _tenant_env(tenant_slug: str, provider: str, suffix: str) -> str:
    """Optional tenant-scoped env hint, e.g. HELP_MAX_BOT_USERNAME."""
    return os.getenv(f"{tenant_slug.upper()}_{provider.upper()}_{suffix}", "").strip()


def main() -> int:
    parser = argparse.ArgumentParser(description="Register dedicated channel accounts")
    parser.add_argument("--tenant", required=True, help="tenant slug, e.g. parkinson or help")
    parser.add_argument("--providers", default="max,vk", help="max,vk,email (default: max,vk)")
    parser.add_argument("--owner", default="platform", choices=("platform", "tenant"))
    parser.add_argument("--mode", default="", help="mock|live; default from MAX_MODE/VK_MODE")
    parser.add_argument("--max-key", default="", help="channel_accounts.key for MAX")
    parser.add_argument("--vk-key", default="", help="channel_accounts.key for VK")
    parser.add_argument("--max-credentials-ref", default="env:MAX")
    parser.add_argument("--vk-credentials-ref", default="env:VK")
    parser.add_argument("--max-address", default="")
    parser.add_argument("--vk-address", default="")
    parser.add_argument("--mail-key", default="")
    parser.add_argument("--mail-credentials-ref", default="env:HELP_MAIL")
    parser.add_argument("--mail-address", default="")
    parser.add_argument("--no-enable", action="store_true", help="create tenant_channels disabled")
    parser.add_argument("--backfill", action="store_true", help="fill account_id on legacy rows")
    parser.add_argument("--enable-care", action="store_true", help="enable care settings for the tenant")
    parser.add_argument("--intro", default="", help="care_settings.intro_text")
    parser.add_argument("--welcome", default="", help="care_settings.welcome_text")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    providers = _split(args.providers)
    if not providers or any(item not in {"max", "vk", "email"} for item in providers):
        parser.error("--providers must be a comma-separated subset of max,vk,email")

    db_path = Path(settings.platform_db_path or ROOT / "data/platform/platform.db")
    if not db_path.exists():
        parser.error(f"platform DB not found: {db_path}")

    platform = PlatformStore(db_path)
    care = CareStore(db_path)
    tenant = platform.get_by_slug(args.tenant)
    if tenant is None:
        parser.error(f"tenant {args.tenant!r} not found in {db_path}")

    for provider in providers:
        if provider == "max":
            key = args.max_key or f"max-{tenant.slug}"
            default_mode = settings.max_mode
            credentials_ref = args.max_credentials_ref
        elif provider == "vk":
            key = args.vk_key or f"vk-{tenant.slug}"
            default_mode = settings.vk_mode
            credentials_ref = args.vk_credentials_ref
        else:
            key = args.mail_key or f"mail-{tenant.slug}"
            default_mode = "mock"
            credentials_ref = args.mail_credentials_ref
        mode = _mode(args.mode or default_mode)
        if provider == "max":
            address = (
                args.max_address
                or _credential_value(credentials_ref, "bot_username")
                or _tenant_env(tenant.slug, "max", "BOT_USERNAME")
                or (settings.max_bot_username if credentials_ref == "env:MAX" else "")
            )
            config = {"bot_username": address}
        elif provider == "vk":
            address = (
                args.vk_address
                or _credential_value(credentials_ref, "community_name")
                or _tenant_env(tenant.slug, "vk", "COMMUNITY_NAME")
                or (settings.vk_community_name if credentials_ref == "env:VK" else "")
            )
            config = {
                "group_id": (
                    _credential_value(credentials_ref, "group_id")
                    or _tenant_env(tenant.slug, "vk", "GROUP_ID")
                    or settings.vk_group_id
                ),
                "community_name": address,
            }
        else:
            address = (
                args.mail_address
                or _credential_value(credentials_ref, "address")
                or _credential_value(credentials_ref, "mailbox")
                or _tenant_env(tenant.slug, "mail", "ADDRESS")
            )
            config = {"address": address, "mailbox": address}
        print(
            f"{provider}: key={key} tenant={tenant.slug}({tenant.id}) "
            f"mode={mode} owner={args.owner} credentials={credentials_ref} "
            f"address={address or '-'}"
        )
        if args.dry_run:
            continue
        account = care.create_account(
            key=key,
            provider=provider,
            tenant_id=tenant.id,
            owner=args.owner,
            status="active",
            mode=mode,
            display_name=tenant.name,
            credentials_ref=credentials_ref,
            config=config,
        )
        channel = care.create_tenant_channel(
            tenant_id=tenant.id,
            account_id=account.id,
            channel=provider,
            address=address,
            enabled=not args.no_enable,
        )
        print(f"  account_id={account.id} tenant_channel_id={channel.id}")
        if args.backfill:
            counts = care.assign_unbound_records(tenant.id, provider, account.id)
            print(
                "  backfill: "
                + ", ".join(f"{table}={count}" for table, count in counts.items())
            )

    if not args.dry_run:
        if args.enable_care:
            updates = {"enabled": True}
            if args.intro:
                updates["intro_text"] = args.intro
            if args.welcome:
                updates["welcome_text"] = args.welcome
            care.update_settings(tenant.id, **updates)
            print("care settings enabled")
        print("done")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
