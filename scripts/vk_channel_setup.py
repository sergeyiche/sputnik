#!/usr/bin/env python3
"""Configure VK Callback API for a dedicated channel account.

The community token must have the ``manage`` and ``messages`` rights.  The
script creates/updates the callback server with the per-account URL, enables
the events the adapter understands, and stores the callback secret and
confirmation code in the account credentials (``env:HELP_VK`` -> ``.env``).

Examples:

    .venv/bin/python scripts/vk_channel_setup.py check --account vk-help
    .venv/bin/python scripts/vk_channel_setup.py servers --account vk-help
    .venv/bin/python scripts/vk_channel_setup.py callback --account vk-help
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")

from apps.api.app.channels import credentials_for  # noqa: E402
from apps.api.app.config import settings  # noqa: E402
from packages.care.store import CareStore  # noqa: E402

API_BASE = "https://api.vk.ru/method"
API_VERSION = "5.199"
CALLBACK_TITLE = "sputnik-care"


def api(method: str, token: str, **params) -> dict:
    data = {"access_token": token, "v": API_VERSION}
    data.update({key: value for key, value in params.items() if value is not None})
    request = urllib.request.Request(
        f"{API_BASE}/{method}",
        data=urllib.parse.urlencode(data).encode(),
        headers={"User-Agent": "spootnik-vk-channel-setup/1.0"},
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            payload = json.loads(response.read().decode())
    except urllib.error.URLError as exc:
        raise SystemExit(f"сеть: {exc}") from exc
    if "error" in payload:
        error = payload["error"]
        raise SystemExit(
            f"{method}: [{error.get('error_code')}] {error.get('error_msg')}"
        )
    return payload.get("response", payload)


def _update_env(desired: dict[str, str]) -> None:
    path = ROOT / ".env"
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    seen: set[str] = set()
    out: list[str] = []
    for line in lines:
        key = line.split("=", 1)[0].strip() if "=" in line and not line.lstrip().startswith("#") else ""
        if key in desired:
            out.append(f"{key}={desired[key]}")
            seen.add(key)
        else:
            out.append(line)
    missing = [key for key in desired if key not in seen]
    if missing:
        out += ["", "# VK channel credentials"]
        out += [f"{key}={desired[key]}" for key in missing]
    path.write_text("\n".join(out).rstrip() + "\n", encoding="utf-8")


def _persist(account, values: dict[str, str]) -> None:
    ref = (account.credentials_ref or "").strip()
    if not ref.startswith("env:"):
        raise SystemExit(
            "This script persists credentials only for env:PREFIX accounts; "
            f"{account.key} uses {ref!r}"
        )
    prefix = ref[4:].strip().upper()
    mapping = {
        "group_id": f"{prefix}_GROUP_ID",
        "community_name": f"{prefix}_COMMUNITY_NAME",
        "callback_secret": f"{prefix}_CALLBACK_SECRET",
        "callback_confirmation": f"{prefix}_CALLBACK_CONFIRMATION",
    }
    desired = {mapping[key]: value for key, value in values.items() if value}
    if desired:
        _update_env(desired)


def _group_id(credentials: dict[str, str]) -> int:
    raw = credentials.get("group_id", "").strip()
    if not raw.isdigit():
        raise SystemExit(
            "group_id is missing; add HELP_VK_GROUP_ID=<number> to .env "
            "(it is visible in the community URL, e.g. vk.com/club123456)"
        )
    return int(raw)


def main() -> int:
    parser = argparse.ArgumentParser(description="VK channel callback setup")
    parser.add_argument("command", choices=("check", "servers", "prepare", "callback"))
    parser.add_argument("--account", default="vk-help", help="channel_accounts.key")
    parser.add_argument("--url", default="", help="callback URL; default per-account")
    args = parser.parse_args()

    db_path = Path(settings.platform_db_path or ROOT / "data/platform/platform.db")
    if not db_path.exists():
        parser.error(f"platform DB not found: {db_path}")
    care = CareStore(db_path)
    account = care.get_account_by_key(args.account)
    if account is None:
        parser.error(f"channel account {args.account!r} not found")
    credentials = credentials_for(account)
    token = credentials.get("token", "")
    if not token:
        parser.error(f"token is not resolved for {account.key}")
    group_id = _group_id(credentials)
    url = args.url or f"https://spootnik.online/v1/care/webhooks/{account.key}/vk"

    if args.command == "check":
        info = api(
            "groups.getById",
            token,
            group_id=group_id,
            fields="description,members_count,screen_name",
        )
        group = (info.get("groups") or [info])[0]
        perms = api("groups.getTokenPermissions", token).get("permissions", [])
        names = [str(item.get("name", "")).lower() for item in perms]
        print(
            "community:",
            group.get("name"),
            "id:", group.get("id"),
            "address:", f"vk.com/{group.get('screen_name')}",
        )
        print("permissions:", ", ".join(names) if names else "—")
        if names and not any("manage" in name or "управлен" in name for name in names):
            print("! token lacks manage: callback settings will not be writable")
        if names and not any("message" in name or "сообщен" in name for name in names):
            print("! token lacks messages: the bot will not be able to reply")
        confirmation = api("groups.getCallbackConfirmationCode", token, group_id=group_id)
        print("confirmation available:", bool(confirmation.get("code")))
        return 0

    if args.command == "servers":
        servers = api("groups.getCallbackServers", token, group_id=group_id).get("items", [])
        for item in servers:
            print(item.get("id"), item.get("url"), item.get("title"))
        return 0

    # callback / prepare
    # The API process reads callback_secret and callback_confirmation from .env
    # on startup.  Persist them first, then restart the API, then set the
    # callback server; otherwise VK's confirmation request would get 503.
    secret = credentials.get("callback_secret", "")
    confirmation = credentials.get("callback_confirmation", "")
    if args.command == "prepare" or not secret or not confirmation:
        secret = secret or secrets.token_hex(24)
        confirmation = api("groups.getCallbackConfirmationCode", token, group_id=group_id).get("code", "")
        info = api("groups.getById", token, group_id=group_id, fields="screen_name")
        group = (info.get("groups") or [info])[0]
        _persist(
            account,
            {
                "group_id": str(group_id),
                "community_name": group.get("screen_name") or credentials.get("community_name", ""),
                "callback_secret": secret,
                "callback_confirmation": confirmation,
            },
        )
        if args.command == "prepare":
            print("callback credentials saved; restart the API before setting the server")
        else:
            print("callback credentials were missing; saved them. Restart the API and rerun callback")
        return 0

    servers = api("groups.getCallbackServers", token, group_id=group_id).get("items", [])
    existing = next((item for item in servers if item.get("url") == url), None)
    if existing is None:
        # Migrate the old shared /webhooks/vk server to the per-account URL.
        # Other callback servers (e.g. a Yandex Function) are left untouched.
        existing = next(
            (
                item
                for item in servers
                if str(item.get("url", "")).rstrip("/").endswith("/v1/care/webhooks/vk")
            ),
            None,
        )
    if existing is None and len(servers) == 1:
        existing = servers[0]
    if existing:
        server_id = existing["id"]
        api(
            "groups.editCallbackServer",
            token,
            group_id=group_id,
            server_id=server_id,
            url=url,
            title=CALLBACK_TITLE,
            secret_key=secret,
        )
        print("callback server updated:", server_id)
    else:
        server_id = api(
            "groups.addCallbackServer",
            token,
            group_id=group_id,
            url=url,
            title=CALLBACK_TITLE,
            secret_key=secret,
        ).get("server_id")
        print("callback server added:", server_id)

    api(
        "groups.setCallbackSettings",
        token,
        group_id=group_id,
        server_id=server_id,
        api_version=API_VERSION,
        message_new=1,
        message_reply=0,
        message_allow=1,
        message_deny=1,
        message_read=0,
        message_typing_state=1,
    )
    # Messages must be enabled at the community level, not only in the token.
    api("groups.edit", token, group_id=group_id, messages=1)
    print("callback enabled:", url)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
