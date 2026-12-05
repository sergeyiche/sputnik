#!/usr/bin/env python3
"""Check MAX bot credentials without printing the token.

Usage: PYTHONPATH=. .venv/bin/python scripts/check-max-bot.py
"""

from __future__ import annotations

import sys

import httpx

from apps.api.app.config import settings


def main() -> int:
    token = settings.max_token
    if not token:
        print("MAX token is not configured (MAX_BOT_TOKEN or MAX_CHAT_BOT)")
        return 2
    verify: bool | str = settings.max_ca_bundle_file or True
    headers = {"Authorization": token}
    try:
        with httpx.Client(timeout=20, verify=verify) as client:
            me = client.get(f"{settings.max_api_base.rstrip('/')}/me", headers=headers)
            if me.status_code != 200:
                print(f"GET /me: HTTP {me.status_code}")
                print(me.text[:300])
                return 1
            bot = me.json()
            print("token: valid")
            print("bot name:", bot.get("name"))
            print("username:", bot.get("username"))
            print("user_id:", bot.get("user_id"))
            updates = client.get(
                f"{settings.max_api_base.rstrip('/')}/updates",
                headers=headers,
                params={"timeout": 0, "limit": 10},
            )
            if updates.status_code == 200:
                payload = updates.json()
                print("long polling: ok, updates:", len(payload.get("updates") or []))
            else:
                print("long polling: HTTP", updates.status_code)
    except Exception as exc:  # noqa: BLE001 - diagnostic script
        print("MAX check failed:", type(exc).__name__, str(exc)[:300])
        return 1
    print("webhook URL:", settings.max_webhook_url or "<not set>")
    print("mode:", settings.max_mode)
    return 0


if __name__ == "__main__":
    sys.exit(main())
