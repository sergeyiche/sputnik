#!/usr/bin/env python3
"""Inspect and configure the MAX webhook subscription.

MAX does not expose webhook settings in the business UI: the subscription is
created through ``POST https://platform-api2.max.ru/subscriptions`` with the
bot token.  This script uses the channel account registry to pick the right
token/secret and prints only URLs and bot metadata.

Examples:

    # inspect the bot and its current subscriptions
    .venv/bin/python scripts/max_setup.py info --account max-help

    # set the webhook after the production endpoint is deployed
    .venv/bin/python scripts/max_setup.py set --account max-help \
        --url https://spootnik.online/v1/care/webhooks/max-help/max

    # remove a subscription
    .venv/bin/python scripts/max_setup.py delete --account max-help \
        --url https://spootnik.online/v1/care/webhooks/max-help/max

The secret is read from the account's credentials (``HELP_MAX_WEBHOOK_SECRET``
for ``env:HELP_MAX``, ``MAX_WEBHOOK_SECRET`` for ``env:MAX`` or the JSON/.env
file).  Never pass the token on the command line.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")

from apps.api.app.channels import credentials_for  # noqa: E402
from apps.api.app.config import settings  # noqa: E402
from packages.care.store import CareStore  # noqa: E402
from packages.messaging.max.adapter import MaxBotAdapter  # noqa: E402

DEFAULT_UPDATE_TYPES = [
    "message_created",
    "bot_started",
    "bot_stopped",
    "dialog_removed",
    "dialog_muted",
]


def _url_for(account) -> str:
    return f"https://spootnik.online/v1/care/webhooks/{account.key}/max"


def _split(value: str) -> list[str]:
    return [item.strip() for item in value.split(",") if item.strip()]


def main() -> int:
    parser = argparse.ArgumentParser(description="MAX webhook setup")
    parser.add_argument("command", choices=("info", "subscriptions", "set", "delete"))
    parser.add_argument("--account", default="max-help", help="channel_accounts.key")
    parser.add_argument("--url", default="", help="webhook URL; default derived from account key")
    parser.add_argument("--secret", default="", help="webhook secret; default from credentials")
    parser.add_argument("--update-types", default=",".join(DEFAULT_UPDATE_TYPES))
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    db_path = Path(settings.platform_db_path or ROOT / "data/platform/platform.db")
    if not db_path.exists():
        parser.error(f"platform DB not found: {db_path}")
    care = CareStore(db_path)
    account = care.get_account_by_key(args.account)
    if account is None:
        parser.error(f"channel account {args.account!r} not found")
    credentials = credentials_for(account)
    if not credentials.get("token"):
        parser.error(f"token is not resolved for {account.key}")

    adapter = MaxBotAdapter(
        token=credentials["token"],
        api_base=credentials.get("api_base") or settings.max_api_base,
        ca_bundle=credentials.get("ca_bundle") or settings.max_ca_bundle_file,
    )
    url = args.url or _url_for(account)

    if args.command == "info":
        bot = adapter.get_me()
        print(
            "bot:",
            {key: bot.get(key) for key in ("user_id", "username", "name", "first_name") if key in bot},
        )
        print("account:", account.key, "mode:", account.mode)
        return 0

    if args.command == "subscriptions":
        for item in adapter.get_subscriptions():
            print(item.get("url"), item.get("update_types"))
        return 0

    if args.command == "set":
        secret = args.secret or credentials.get("webhook_secret", "")
        if not secret:
            parser.error(
                "webhook secret is not set; add HELP_MAX_WEBHOOK_SECRET to the account credentials"
            )
        if args.dry_run:
            print("would set", url, "with updates", _split(args.update_types))
            return 0
        ok = adapter.set_webhook(url, secret, update_types=_split(args.update_types))
        print("subscription set" if ok else "subscription failed")
        return 0 if ok else 1

    if args.command == "delete":
        if args.dry_run:
            print("would delete", url)
            return 0
        ok = adapter.delete_subscription(url)
        print("subscription deleted" if ok else "delete failed")
        return 0 if ok else 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
