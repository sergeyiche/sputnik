#!/usr/bin/env python3
"""End-to-end check of the agent quality access flow.

The script is intentionally black-box: it uses only the public HTTP API of a
running stand or local instance.  It:

1. logs in as a tenant administrator;
2. issues a short-lived agent grant;
3. exchanges the one-time claim for a bearer token;
4. finds the target session through the tenant session list;
5. resolves a session/trace link;
6. fetches and validates the Evidence Bundle;
7. optionally resolves a session-only link;
8. revokes the grant and verifies that the token stops working.

Secrets are read from ``E2E_*`` environment variables when arguments are not
passed.  The script never prints claim codes or bearer tokens.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SCHEMA = ROOT / "docs" / "schemas" / "quality-bundle.schema.json"


def _env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default=_env("E2E_BASE_URL", "http://127.0.0.1:8000"))
    parser.add_argument("--host", default=_env("E2E_TENANT_HOST"), help="Tenant Host header")
    parser.add_argument("--admin-email", default=_env("E2E_ADMIN_EMAIL"))
    parser.add_argument("--admin-password", default=_env("E2E_ADMIN_PASSWORD"))
    parser.add_argument("--session-id", default=_env("E2E_SESSION_ID"))
    parser.add_argument("--message-id", type=int, default=int(_env("E2E_MESSAGE_ID", "0") or 0))
    parser.add_argument("--schema", default=str(DEFAULT_SCHEMA))
    parser.add_argument("--timeout", type=float, default=60.0)
    parser.add_argument("--no-revoke", action="store_true", help="Keep the grant after checks")
    return parser.parse_args()


def _fail(message: str, response: httpx.Response | None = None) -> None:
    if response is not None:
        body = response.text[:800].replace("\n", " ")
        print(f"FAIL: {message} (HTTP {response.status_code}): {body}", file=sys.stderr)
    else:
        print(f"FAIL: {message}", file=sys.stderr)
    raise SystemExit(1)


def _expect(response: httpx.Response, expected: int, what: str) -> Any:
    if response.status_code != expected:
        _fail(what, response)
    if response.headers.get("content-type", "").startswith("application/json"):
        return response.json()
    return None


def _bundle_url(response: httpx.Response, expected: int) -> tuple[dict[str, Any], str]:
    body = _expect(response, expected, "resolve") or {}
    message_id = body.get("message_id")
    bundle_url = body.get("bundle_url")
    if not message_id or not bundle_url:
        _fail(f"resolve не вернул message_id/bundle_url: {body}")
    if body.get("trace_available") is not True:
        _fail(f"у сообщения нет трейса: {body}")
    return body, str(bundle_url)


def main() -> int:
    args = _parse_args()
    missing = [
        name
        for name, value in {
            "host": args.host,
            "admin-email": args.admin_email,
            "admin-password": args.admin_password,
            "session-id": args.session_id,
        }.items()
        if not value
    ]
    if missing:
        _fail("не заданы обязательные параметры: " + ", ".join(missing))

    base_url = args.base_url.rstrip("/")
    tenant_host = args.host
    scheme = "https" if base_url.startswith("https://") else "http"
    schema_path = Path(args.schema)
    try:
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
    except OSError as exc:
        _fail(f"не удалось прочитать схему bundle: {exc}")

    admin_headers = {"Host": tenant_host}
    admin = httpx.Client(
        base_url=base_url,
        headers=admin_headers,
        timeout=args.timeout,
        follow_redirects=True,
    )
    agent = httpx.Client(base_url=base_url, timeout=args.timeout, follow_redirects=True)
    grant_id: str | None = None
    token: str | None = None
    try:
        health = admin.get("/health")
        _expect(health, 200, "GET /health")
        print("OK  health")

        login = admin.post(
            "/v1/admin/login",
            json={"username": args.admin_email, "password": args.admin_password},
        )
        _expect(login, 200, "вход администратора тенанта")
        print("OK  login")

        issued = admin.post(
            "/v1/admin/agent-grants",
            json={
                "reason": "E2E проверка Agent Quality API",
                "scopes": ["quality:read"],
            },
        )
        issued_body = _expect(issued, 201, "создание agent grant")
        grant_id = issued_body.get("id")
        claim = issued_body.get("claim_code")
        if not grant_id or not claim:
            _fail("в ответе нет grant id или claim-кода")
        print(f"OK  grant {grant_id}")

        exchanged = agent.post("/v1/agent/grants/exchange", json={"claim_code": claim})
        exchange_body = _expect(exchanged, 200, "обмен claim-кода")
        token = exchange_body.get("access_token")
        if not token:
            _fail("в ответе нет bearer-токена")
        print("OK  claim exchange (token скрыт)")

        auth = {"Authorization": f"Bearer {token}"}
        capabilities = agent.get("/v1/agent/capabilities", headers=auth)
        cap_body = _expect(capabilities, 200, "capabilities") or {}
        tool_names = {tool.get("name") for tool in cap_body.get("tools", [])}
        needed = {
            "quality.capabilities",
            "quality.list_sessions",
            "quality.resolve_link",
            "quality.get_bundle",
        }
        if not needed.issubset(tool_names):
            _fail(f"capabilities не содержит нужные инструменты: {sorted(tool_names)}")
        if cap_body.get("tenant", {}).get("slug") != tenant_host.split(".")[0]:
            _fail(f"неожиданный tenant в capabilities: {cap_body.get('tenant')}")
        print("OK  capabilities")

        sessions_found = False
        cursor: str | None = None
        while True:
            params = {
                "from": "2020-01-01T00:00:00Z",
                "to": "2030-01-01T00:00:00Z",
                "limit": 100,
            }
            if cursor:
                params["cursor"] = cursor
            sessions_response = agent.get("/v1/agent/sessions", headers=auth, params=params)
            sessions_body = _expect(sessions_response, 200, "список сессий") or {}
            if "no-store" not in sessions_response.headers.get("cache-control", ""):
                _fail("список сессий не помечен Cache-Control: no-store")
            items = sessions_body.get("items") or []
            if any(item.get("session_id") == args.session_id for item in items):
                sessions_found = True
                break
            cursor = sessions_body.get("next_cursor")
            if not cursor:
                break
        if not sessions_found:
            _fail(f"сессия {args.session_id} не найдена в списке сессий")
        print("OK  sessions list")

        message_id = args.message_id or None
        if message_id is None:
            session_link = (
                f"{scheme}://{tenant_host}/admin/sessions?session={quote(args.session_id, safe='')}"
            )
            candidates_response = agent.post(
                "/v1/agent/resolve",
                headers=auth,
                json={"url": session_link},
            )
            candidates = _expect(candidates_response, 200, "resolve ссылки на сессию") or {}
            if candidates.get("selection") != "session_candidates":
                _fail(f"неожиданный ответ resolve без message_id: {candidates}")
            messages = candidates.get("assistant_messages") or []
            if not messages:
                _fail("в сессии нет assistant-сообщений")
            message_id = next(
                (item["message_id"] for item in messages if item.get("trace_available")),
                None,
            )
            if message_id is None:
                _fail("не найден assistant с трейсом")
            print("OK  session-only resolve")

        link = (
            f"{scheme}://{tenant_host}/admin/sessions"
            f"?session={quote(args.session_id, safe='')}&trace={message_id}"
        )
        resolved = agent.post("/v1/agent/resolve", headers=auth, json={"url": link})
        resolve_body, bundle_url = _bundle_url(resolved, 200)
        if resolve_body.get("message_id") != message_id:
            _fail(f"resolve вернул другое сообщение: {resolve_body}")
        print(f"OK  resolve message {message_id}")

        bundle_response = agent.get(bundle_url, headers=auth)
        bundle = _expect(bundle_response, 200, "получение Evidence Bundle") or {}
        errors = sorted(
            Draft202012Validator(schema).iter_errors(bundle),
            key=lambda error: list(error.path),
        )
        if errors:
            _fail(f"bundle не проходит схему: {errors[0].message}")
        if bundle.get("source", {}).get("session_id") != args.session_id:
            _fail("bundle относится к другой сессии")
        if bundle.get("source", {}).get("message_id") != message_id:
            _fail("bundle относится к другому сообщению")
        if bundle.get("trace", {}).get("available") is not True:
            _fail("bundle не содержит доступного трейса")
        if bundle.get("trace", {}).get("data", {}).get("kind") != "answer_trace":
            _fail("в bundle не answer_trace")
        if bundle.get("effective_config", {}).get("route", {}).get("entrypoint") not in {
            "widget",
            "care",
            "unknown",
        }:
            _fail("неизвестный entrypoint в bundle")
        print(
            "OK  bundle"
            f" {bundle.get('bundle_id')} bytes={bundle.get('limits', {}).get('bytes')}"
        )

        if not args.no_revoke and grant_id:
            revoked = admin.delete(f"/v1/admin/agent-grants/{grant_id}")
            _expect(revoked, 204, "отзыв grant")
            blocked = agent.get(bundle_url, headers=auth)
            if blocked.status_code != 401:
                _fail(f"токен не перестал работать после отзыва: HTTP {blocked.status_code}", blocked)
            if blocked.json().get("error", {}).get("code") != "GRANT_REVOKED":
                _fail(f"неожиданный код после отзыва: {blocked.text}")
            print("OK  revocation")

    except httpx.HTTPError as exc:
        _fail(f"сетевая ошибка: {exc}")
    finally:
        admin.close()
        agent.close()

    print("E2E PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
