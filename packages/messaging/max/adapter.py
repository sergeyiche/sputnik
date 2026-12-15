"""MAX Bot API transport.

Live mode uses the documented ``platform-api2.max.ru`` endpoints. Mock mode
returns deterministic message ids and never touches the network, so the whole
L1/L2 flow can be developed before the bot is created.
"""

from __future__ import annotations

import hmac
import uuid
from datetime import UTC, datetime
from typing import Any, Mapping

import httpx

from packages.messaging.base import InboundUpdate, SendResult

_MAX_API = "https://platform-api2.max.ru"


class MaxBotAdapter:
    channel = "max"

    def __init__(
        self,
        *,
        token: str,
        api_base: str = _MAX_API,
        ca_bundle: str = "",
        timeout: float = 15.0,
    ) -> None:
        self._token = (token or "").strip()
        self._api_base = (api_base or _MAX_API).rstrip("/")
        self._ca_bundle = ca_bundle.strip()
        self._timeout = timeout

    @property
    def configured(self) -> bool:
        return bool(self._token)

    def _client(self) -> httpx.Client:
        verify: bool | str = self._ca_bundle or True
        return httpx.Client(timeout=self._timeout, verify=verify)

    def send_text(self, external_id: str, text: str, *, reply_to: str = "") -> SendResult:
        if not self._token:
            return SendResult.failed("MAX bot token is not configured")
        if not external_id:
            return SendResult.failed("MAX user_id is empty")
        body: dict[str, Any] = {"text": text[:4000]}
        if reply_to:
            body["link"] = {"type": "reply", "mid": reply_to}
        try:
            with self._client() as client:
                response = client.post(
                    f"{self._api_base}/messages",
                    params={"user_id": external_id},
                    headers={"Authorization": self._token},
                    json=body,
                )
        except Exception as exc:  # noqa: BLE001 - transport errors are retryable
            return SendResult.failed(str(exc))
        if response.status_code == 401:
            return SendResult.failed("MAX 401: invalid token")
        if response.status_code == 403:
            return SendResult.failed("MAX 403: bot blocked or no access")
        if response.status_code == 429:
            return SendResult.failed("MAX 429: rate limit")
        if response.status_code >= 400:
            return SendResult.failed(f"MAX {response.status_code}: {response.text[:300]}")
        try:
            payload = response.json()
        except ValueError:
            return SendResult.sent()
        mid = (
            ((payload.get("message") or {}).get("body") or {}).get("mid")
            or (payload.get("message") or {}).get("mid")
            or ""
        )
        return SendResult.sent(str(mid))

    def get_updates(self, *, marker: int | None = None, timeout: int = 30, limit: int = 100) -> dict[str, Any]:
        """Long polling; MAX recommends it only for development and testing."""
        if not self._token:
            raise RuntimeError("MAX bot token is not configured")
        wait = max(0, min(int(timeout), 90))
        params: dict[str, Any] = {"timeout": wait, "limit": max(1, min(int(limit), 1000))}
        if marker is not None:
            params["marker"] = marker
        verify: bool | str = self._ca_bundle or True
        with httpx.Client(timeout=max(self._timeout, wait + 10), verify=verify) as client:
            response = client.get(
                f"{self._api_base}/updates",
                headers={"Authorization": self._token},
                params=params,
            )
        response.raise_for_status()
        payload = response.json()
        return payload if isinstance(payload, dict) else {}

    def get_me(self) -> dict[str, Any]:
        """Bot profile (GET /me)."""
        if not self._token:
            raise RuntimeError("MAX bot token is not configured")
        with self._client() as client:
            response = client.get(
                f"{self._api_base}/me",
                headers={"Authorization": self._token},
            )
        response.raise_for_status()
        payload = response.json()
        return payload if isinstance(payload, dict) else {}

    def get_subscriptions(self) -> list[dict[str, Any]]:
        """Current webhook subscriptions (GET /subscriptions)."""
        if not self._token:
            raise RuntimeError("MAX bot token is not configured")
        with self._client() as client:
            response = client.get(
                f"{self._api_base}/subscriptions",
                headers={"Authorization": self._token},
            )
        response.raise_for_status()
        payload = response.json()
        if isinstance(payload, dict):
            items = payload.get("subscriptions")
            return items if isinstance(items, list) else []
        return payload if isinstance(payload, list) else []

    def delete_subscription(self, url: str) -> bool:
        """Remove one webhook subscription (DELETE /subscriptions?url=...)."""
        if not self._token:
            return False
        with self._client() as client:
            response = client.delete(
                f"{self._api_base}/subscriptions",
                headers={"Authorization": self._token},
                params={"url": url},
            )
        return response.status_code == 200

    def set_webhook(self, url: str, secret: str, *, update_types: list[str] | None = None) -> bool:
        if not self._token:
            return False
        types = update_types or [
            "message_created",
            "bot_started",
            "bot_stopped",
            "dialog_removed",
            "dialog_muted",
        ]
        with self._client() as client:
            response = client.post(
                f"{self._api_base}/subscriptions",
                headers={"Authorization": self._token},
                json={"url": url, "update_types": types, "secret": secret},
            )
        return response.status_code == 200

    def verify_webhook(self, headers: Mapping[str, str], secret: str) -> bool:
        if not secret:
            return False
        supplied = headers.get("x-max-bot-api-secret", "")
        return hmac.compare_digest(str(supplied), secret)

    def parse_update(self, payload: dict[str, Any]) -> InboundUpdate | None:
        update_type = str(payload.get("update_type") or "")
        received = datetime.now(UTC)
        user = payload.get("user") or {}
        chat_id = str(payload.get("chat_id") or "")
        user_name = _display_name(user)
        user_id = str(
            user.get("user_id")
            or (payload.get("message") or {}).get("sender", {}).get("user_id")
            or chat_id
        )
        if update_type == "bot_started":
            return InboundUpdate(
                channel=self.channel,
                kind="started",
                external_id=user_id,
                external_chat_id=chat_id or user_id,
                external_message_id="",
                text="",
                payload=str(payload.get("payload") or ""),
                received_at=received,
                raw=payload,
                user_name=user_name,
            )
        if update_type == "message_created":
            message = payload.get("message") or {}
            body = message.get("body") or {}
            sender = message.get("sender") or user
            return InboundUpdate(
                channel=self.channel,
                kind="message",
                external_id=str(sender.get("user_id") or user_id),
                external_chat_id=str(message.get("recipient", {}).get("chat_id") or chat_id),
                external_message_id=str(body.get("mid") or message.get("mid") or ""),
                text=str(body.get("text") or ""),
                payload="",
                received_at=received,
                raw=payload,
                user_name=_display_name(sender),
            )
        if update_type in {"bot_stopped", "dialog_removed"}:
            return InboundUpdate(
                channel=self.channel,
                kind="stopped",
                external_id=user_id,
                external_chat_id=chat_id or user_id,
                external_message_id="",
                text="",
                payload="",
                received_at=received,
                raw=payload,
            )
        if update_type == "dialog_muted":
            return InboundUpdate(
                channel=self.channel,
                kind="muted",
                external_id=user_id,
                external_chat_id=chat_id or user_id,
                external_message_id="",
                text="",
                payload="",
                received_at=received,
                raw=payload,
            )
        return None


def _display_name(user: Mapping[str, Any]) -> str:
    first = str(user.get("first_name") or "").strip()
    last = str(user.get("last_name") or "").strip()
    name = " ".join(part for part in (first, last) if part).strip()
    if name:
        return name[:200]
    return str(user.get("name") or "").strip()[:200]


class MockMaxAdapter(MaxBotAdapter):
    """Network-free adapter for development and tests."""

    def __init__(self) -> None:
        super().__init__(token="")

    def send_text(self, external_id: str, text: str, *, reply_to: str = "") -> SendResult:
        return SendResult.mock(f"mock-{uuid.uuid4().hex[:12]}")

    def get_updates(self, *, marker: int | None = None, timeout: int = 30, limit: int = 100) -> dict[str, Any]:
        """Long polling; MAX recommends it only for development and testing."""
        if not self._token:
            raise RuntimeError("MAX bot token is not configured")
        wait = max(0, min(int(timeout), 90))
        params: dict[str, Any] = {"timeout": wait, "limit": max(1, min(int(limit), 1000))}
        if marker is not None:
            params["marker"] = marker
        verify: bool | str = self._ca_bundle or True
        with httpx.Client(timeout=max(self._timeout, wait + 10), verify=verify) as client:
            response = client.get(
                f"{self._api_base}/updates",
                headers={"Authorization": self._token},
                params=params,
            )
        response.raise_for_status()
        payload = response.json()
        return payload if isinstance(payload, dict) else {}

    def set_webhook(self, url: str, secret: str, *, update_types: list[str] | None = None) -> bool:
        return True

    def verify_webhook(self, headers: Mapping[str, str], secret: str) -> bool:
        return True
