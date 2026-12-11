#!/usr/bin/env python3
"""Настройка сообщества VK «Спутник» через API.

Токен и id сообщества берутся из `.secrets/vk.env` (или из окружения).
Команды:

    check                    проверить ключ, сообщество и confirmation-код
    edit                     название, описание, статус, включить сообщения
    cover <file.png>         загрузить обложку (1590x400)
    callback                 добавить сервер Callback API и включить события
    write-env                перенести значения в `.env` (VK_MODE=callback и др.)
    all                      edit + cover + callback + write-env

Запуск: .venv/bin/python scripts/vk_setup.py check
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
import secrets as pysecrets
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENV_LOCAL = ROOT / ".env"
ENV_SECRETS = ROOT / ".secrets" / "vk.env"

API_BASE = "https://api.vk.ru/method"
API_VERSION = "5.199"
CALLBACK_URL = "https://spootnik.online/v1/care/webhooks/vk"
CALLBACK_TITLE = "sputnik-care"

TITLE = "Спутник — ИИ-помощник для НКО"
STATUS = "ИИ-помощник, который отвечает по документам организации — круглосуточно и со ссылками на источники."
DESCRIPTION = """«Спутник» — ИИ-помощник для некоммерческих организаций. Отвечает на вопросы благополучателей и сотрудников по документам организации: устав, программы помощи, методички, ответы на частые вопросы. Опирается не на «память» языковой модели, а на вашу базу знаний — и показывает источники.

Что здесь:
— как подключить ИИ-помощника к сайту и мессенджерам;
— примеры вопросов и ответов из практики НКО;
— как подготовить документы, написать промпт и оценить качество ответов.

Платформа: https://spootnik.online
Для НКО: https://spootnik.online/nko/
Пример внедрения: https://spootnik.online/keys/dvizhenie-zhizn/
Связь: privet@spootnik.online"""


class VkError(RuntimeError):
    def __init__(self, method: str, code, message, extra=None):
        self.method = method
        self.code = code
        self.message = message
        self.extra = extra or {}
        super().__init__(f"{method}: [{code}] {message}")


def load_env() -> dict[str, str]:
    """`.env` → `.secrets/vk.env` (перекрывает) → os.environ (наивысший приоритет)."""
    values: dict[str, str] = {}
    for path in (ENV_LOCAL, ENV_SECRETS):
        if not path.exists():
            continue
        for raw in path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, val = line.partition("=")
            values[key.strip()] = val.strip().strip('"').strip("'")
    for key, val in os.environ.items():
        if key.startswith("VK_"):
            values[key] = val
    return values


def api(method: str, token: str, **params) -> dict:
    data = {"access_token": token, "v": API_VERSION}
    data.update({k: v for k, v in params.items() if v is not None})
    req = urllib.request.Request(
        f"{API_BASE}/{method}",
        data=urllib.parse.urlencode(data).encode(),
        headers={"User-Agent": "spootnik-vk-setup/1.0"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            payload = json.loads(resp.read().decode())
    except urllib.error.URLError as exc:
        raise SystemExit(f"сеть: {exc}") from exc
    if "error" in payload:
        err = payload["error"]
        raise VkError(method, err.get("error_code"), err.get("error_msg"), err)
    return payload.get("response", payload)


def upload_file(url: str, field: str, path: Path) -> dict:
    boundary = "----spootnik" + pysecrets.token_hex(8)
    mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="{field}"; filename="{path.name}"\r\n'
        f"Content-Type: {mime}\r\n\r\n"
    ).encode() + path.read_bytes() + f"\r\n--{boundary}--\r\n".encode()
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read().decode())


def require(env: dict[str, str], *keys: str) -> None:
    missing = [k for k in keys if not env.get(k)]
    if missing:
        raise SystemExit(
            "не хватает переменных: "
            + ", ".join(missing)
            + f"\nзаполните {ENV_SECRETS} (шаблон: docs/vk-community-setup.md §3)"
        )


def group_id(env: dict[str, str]) -> int:
    raw = env.get("VK_GROUP_ID", "").strip()
    if not raw.isdigit():
        raise SystemExit(f"VK_GROUP_ID должен быть числом, получено: {raw!r}")
    return int(raw)


def cmd_check(env: dict[str, str]) -> None:
    require(env, "VK_GROUP_ID", "VK_COMMUNITY_TOKEN")
    gid, token = group_id(env), env["VK_COMMUNITY_TOKEN"]
    info = api(
        "groups.getById",
        token,
        group_id=gid,
        fields="description,members_count,status,screen_name,cover",
    )
    group = (info.get("groups") or [info])[0]
    perms = api("groups.getTokenPermissions", token)
    names = [str(p.get("name", "")).lower() for p in perms.get("permissions", [])]
    print(f"сообщество: {group.get('name')}  (id {group.get('id')})")
    print(f"адрес:      vk.com/{group.get('screen_name')}")
    print(f"участники:  {group.get('members_count')}")
    print("права ключа: " + (", ".join(names) if names else "—"))
    if names and not any("manage" in n or "управлен" in n for n in names):
        print("! нет права «Управление сообществом» — callback и описание не настроятся")
    if names and not any("message" in n or "сообщен" in n for n in names):
        print("! нет права «Сообщения сообщества» — бот не сможет отвечать")
    confirmation = api("groups.getCallbackConfirmationCode", token, group_id=gid)
    print(f"confirmation: {confirmation.get('code')}")


def cmd_edit(env: dict[str, str]) -> None:
    require(env, "VK_GROUP_ID", "VK_COMMUNITY_TOKEN")
    gid, token = group_id(env), env["VK_COMMUNITY_TOKEN"]
    api(
        "groups.edit",
        token,
        group_id=gid,
        title=TITLE,
        description=DESCRIPTION,
        website="https://spootnik.online",
        messages=1,
    )
    print("описание, название и сообщения обновлены")


def cmd_cover(env: dict[str, str], path: Path) -> None:
    require(env, "VK_GROUP_ID", "VK_COMMUNITY_TOKEN")
    if not path.exists():
        raise SystemExit(f"файл не найден: {path}")
    gid, token = group_id(env), env["VK_COMMUNITY_TOKEN"]
    upload = api(
        "photos.getOwnerCoverPhotoUploadServer",
        token,
        group_id=gid,
        crop_x=0,
        crop_y=0,
        crop_x2=1590,
        crop_y2=400,
    )
    uploaded = upload_file(upload["upload_url"], "photo", path)
    if "hash" not in uploaded:
        raise SystemExit(f"загрузка не удалась: {uploaded}")
    api(
        "photos.saveOwnerCoverPhoto",
        token,
        hash=uploaded["hash"],
        photo=uploaded["photo"],
    )
    print(f"обложка загружена: {path.name}")


def cmd_callback(env: dict[str, str]) -> None:
    require(env, "VK_GROUP_ID", "VK_COMMUNITY_TOKEN")
    gid, token = group_id(env), env["VK_COMMUNITY_TOKEN"]
    secret = env.get("VK_CALLBACK_SECRET") or pysecrets.token_hex(24)

    servers = api("groups.getCallbackServers", token, group_id=gid).get("items", [])
    existing = next((s for s in servers if s.get("url") == CALLBACK_URL), None)
    if existing:
        api(
            "groups.editCallbackServer",
            token,
            group_id=gid,
            server_id=existing["id"],
            url=CALLBACK_URL,
            title=CALLBACK_TITLE,
            secret_key=secret,
        )
        server_id = existing["id"]
        print(f"сервер обновлён: id={server_id}")
    else:
        server_id = api(
            "groups.addCallbackServer",
            token,
            group_id=gid,
            url=CALLBACK_URL,
            title=CALLBACK_TITLE,
            secret_key=secret,
        ).get("server_id")
        print(f"сервер добавлен: id={server_id}")

    api(
        "groups.setCallbackSettings",
        token,
        group_id=gid,
        server_id=server_id,
        api_version=API_VERSION,
        message_new=1,
        message_reply=1,
        message_allow=1,
        message_deny=1,
        message_read=1,
        message_typing_state=0,
    )
    confirmation = api("groups.getCallbackConfirmationCode", token, group_id=gid).get("code")
    print(f"события включены; confirmation: {confirmation}")
    env["VK_CALLBACK_SECRET"] = secret
    env["VK_CALLBACK_CONFIRMATION"] = confirmation


def cmd_write_env(env: dict[str, str]) -> None:
    require(env, "VK_GROUP_ID", "VK_COMMUNITY_TOKEN")
    if not env.get("VK_CALLBACK_CONFIRMATION"):
        require(env, "VK_GROUP_ID", "VK_COMMUNITY_TOKEN")
        gid, token = group_id(env), env["VK_COMMUNITY_TOKEN"]
        env["VK_CALLBACK_CONFIRMATION"] = api(
            "groups.getCallbackConfirmationCode", token, group_id=gid
        ).get("code")
    env.setdefault("VK_CALLBACK_SECRET", pysecrets.token_hex(24))

    desired = {
        "VK_MODE": "callback",
        "VK_API_BASE": f"{API_BASE}",
        "VK_API_VERSION": API_VERSION,
        "VK_GROUP_ID": str(group_id(env)),
        "VK_COMMUNITY_TOKEN": env["VK_COMMUNITY_TOKEN"],
        "VK_COMMUNITY_NAME": env.get("VK_COMMUNITY_NAME") or TITLE,
        "VK_CALLBACK_SECRET": env["VK_CALLBACK_SECRET"],
        "VK_CALLBACK_CONFIRMATION": env["VK_CALLBACK_CONFIRMATION"],
        "VK_CALLBACK_URL": CALLBACK_URL,
    }
    lines = ENV_LOCAL.read_text(encoding="utf-8").splitlines() if ENV_LOCAL.exists() else []
    seen: set[str] = set()
    out: list[str] = []
    for line in lines:
        key = line.split("=", 1)[0].strip() if "=" in line and not line.lstrip().startswith("#") else ""
        if key in desired:
            out.append(f"{key}={desired[key]}")
            seen.add(key)
        else:
            out.append(line)
    missing = [k for k in desired if k not in seen]
    if missing:
        out += ["", "# VK (Сообщество «Спутник»)"]
        out += [f"{k}={desired[k]}" for k in missing]
    ENV_LOCAL.write_text("\n".join(out).rstrip() + "\n", encoding="utf-8")
    print(f".env обновлён: {', '.join(desired)}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Настройка сообщества VK «Спутник»")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check")
    sub.add_parser("edit")
    cover = sub.add_parser("cover")
    cover.add_argument("file", nargs="?", default="branding/vk/cover-1590x400.png")
    sub.add_parser("callback")
    sub.add_parser("write-env")
    sub.add_parser("all")
    args = parser.parse_args()

    env = load_env()
    try:
        if args.cmd == "check":
            cmd_check(env)
        elif args.cmd == "edit":
            cmd_edit(env)
        elif args.cmd == "cover":
            cmd_cover(env, (ROOT / args.file).resolve())
        elif args.cmd == "callback":
            cmd_callback(env)
            print("секрет сохранён только в памяти; запустите write-env, чтобы записать .env")
        elif args.cmd == "write-env":
            cmd_write_env(env)
        elif args.cmd == "all":
            cmd_edit(env)
            cmd_cover(env, ROOT / "branding" / "vk" / "cover-1590x400.png")
            cmd_callback(env)
            cmd_write_env(env)
    except VkError as exc:
        print(f"ошибка VK: {exc}", file=sys.stderr)
        extra = exc.extra
        if exc.code == 5:
            print("ключ недействителен или отозван — создайте новый в «Работа с API»", file=sys.stderr)
        elif exc.code == 15:
            print("нет доступа: ключ без права «Управление сообществом»", file=sys.stderr)
        elif exc.code == 27:
            print("ключ не является ключом сообщества", file=sys.stderr)
        elif extra.get("error_msg"):
            print(extra["error_msg"], file=sys.stderr)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
