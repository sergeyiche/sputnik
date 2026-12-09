"""VK community bot transport: messages.send, Callback API and Long Poll."""

from __future__ import annotations

import hmac
import secrets
import uuid
from datetime import UTC, datetime
from typing import Any, Mapping

import httpx

from packages.messaging.base import InboundUpdate, SendResult


class VkApiError(Exception):
    def __init__(self, code: int, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(f"VK API {code}: {message}")


class VkBotAdapter:
    channel = "vk"

    def __init__(
        self,
        *,
        token: str,
        group_id: str = "",
        api_base: str = "https://api.vk.ru/method",
        api_version: str = "5.199",
        timeout: float = 15.0,
    ) -> None:
        self._token = (token or "").strip()
        self._group_id = (group_id or "").strip()
        self._api_base = (api_base or "https://api.vk.ru/method").rstrip("/")
        self._api_version = (api_version or "5.199").strip()
        self._timeout = timeout

    @property
    def configured(self) -> bool:
        return bool(self._token)

    def _client(self) -> httpx.Client:
        return httpx.Client(timeout=self._timeout)

    def call(self, method: str, **params: Any) -> Any:
        if not self._token:
            raise VkApiError(5, "community token is not configured")
        payload = {key: value for key, value in params.items() if value is not None}
        payload["v"] = self._api_version
        try:
            with self._client() as client:
                response = client.post(
                    f"{self._api_base}/{method}",
                    headers={"Authorization": f"Bearer {self._token}"},
                    data=payload,
                )
        except Exception as exc:  # noqa: BLE001 - transport errors are retryable
            raise VkApiError(10, str(exc)) from exc
        try:
            body = response.json()
        except ValueError as exc:
            raise VkApiError(10, f"invalid JSON: {response.text[:200]}") from exc
        error = body.get("error") if isinstance(body, dict) else None
        if isinstance(error, dict):
            raise VkApiError(int(error.get("error_code") or 0), str(error.get("error_msg") or "unknown"))
        return body.get("response") if isinstance(body, dict) else None

    def send_text(
        self,
        external_id: str,
        text: str,
        *,
        reply_to: str = "",
        random_id: int | None = None,
    ) -> SendResult:
        if not self._token:
            return SendResult.failed("VK community token is not configured", error_code="5")
        if not external_id:
            return SendResult.failed("VK peer_id is empty")
        rid = random_id if isinstance(random_id, int) and random_id > 0 else secrets.randbelow(2**31 - 1) + 1
        try:
            response = self.call(
                "messages.send",
                peer_id=external_id,
                message=text[:9000],
                random_id=rid,
                dont_parse_links=1,
                **({"reply_to": reply_to} if reply_to else {}),
            )
        except VkApiError as exc:
            if exc.code in {901, 902}:
                return SendResult.privacy(str(exc))
            if exc.code == 1021:
                return SendResult.privacy(str(exc))
            return SendResult.failed(str(exc), error_code=str(exc.code))
        return SendResult.sent(str(response or ""))

    def verify_callback(self, secret: str, configured_secret: str) -> bool:
        if not configured_secret:
            return False
        return hmac.compare_digest(str(secret or ""), str(configured_secret))

    def parse_update(self, payload: dict[str, Any]) -> InboundUpdate | None:
        event_type = str(payload.get("type") or "")
        group_id = str(payload.get("group_id") or "")
        if group_id and self._group_id and group_id != self._group_id:
            return None
        event_id = str(payload.get("event_id") or "")
        obj = payload.get("object")
        if not isinstance(obj, dict):
            obj = {}
        if event_type == "message_new":
            message = obj.get("message") if isinstance(obj.get("message"), dict) else obj
            from_id = str(message.get("from_id") or "")
            peer_id = str(message.get("peer_id") or from_id)
            received = datetime.now(UTC)
            date = message.get("date")
            if isinstance(date, (int, float)):
                received = datetime.fromtimestamp(date, UTC)
            return InboundUpdate(
                channel=self.channel,
                kind="message",
                external_id=from_id,
                external_chat_id=peer_id,
                external_message_id=str(message.get("id") or message.get("conversation_message_id") or ""),
                text=str(message.get("text") or ""),
                payload="",
                received_at=received,
                raw=payload,
                ref=str(message.get("ref") or ""),
                event_id=event_id,
            )
        if event_type == "message_allow":
            return InboundUpdate(
                channel=self.channel,
                kind="allow",
                external_id=str(obj.get("user_id") or ""),
                external_chat_id=str(obj.get("user_id") or ""),
                external_message_id="",
                text="",
                payload="",
                received_at=datetime.now(UTC),
                raw=payload,
                ref=str(obj.get("key") or ""),
                event_id=event_id,
            )
        if event_type == "message_deny":
            return InboundUpdate(
                channel=self.channel,
                kind="deny",
                external_id=str(obj.get("user_id") or ""),
                external_chat_id=str(obj.get("user_id") or ""),
                external_message_id="",
                text="",
                payload="",
                received_at=datetime.now(UTC),
                raw=payload,
                event_id=event_id,
            )
        if event_type == "message_typing_state":
            return InboundUpdate(
                channel=self.channel,
                kind="typing",
                external_id=str(obj.get("from_id") or ""),
                external_chat_id=str(obj.get("from_id") or ""),
                external_message_id="",
                text="",
                payload="",
                received_at=datetime.now(UTC),
                raw=payload,
                event_id=event_id,
            )
        return None

    def get_long_poll_server(self) -> dict[str, Any]:
        response = self.call("groups.getLongPollServer", group_id=self._group_id)
        return response if isinstance(response, dict) else {}

    def check_long_poll(
        self,
        *,
        server: str,
        key: str,
        ts: str,
        wait: int = 25,
    ) -> dict[str, Any]:
        with httpx.Client(timeout=max(30, wait + 10)) as client:
            response = client.get(
                server,
                params={"act": "a_check", "key": key, "ts": ts, "wait": max(1, min(int(wait), 90))},
            )
        response.raise_for_status()
        body = response.json()
        return body if isinstance(body, dict) else {}

    def get_user_profile(self, user_id: str) -> dict[str, str]:
        """Public VK profile fields available to a community token.

        VK only returns a phone for users who explicitly expose it in the
        ``contacts`` field; for most community dialogs it is absent.
        """
        if not user_id:
            return {}
        try:
            response = self.call(
                "users.get",
                user_ids=user_id,
                fields="screen_name,contacts,city",
            )
        except VkApiError:
            return {}
        if not isinstance(response, list) or not response:
            return {}
        item = response[0]
        if not isinstance(item, dict):
            return {}
        first = str(item.get("first_name") or "").strip()
        last = str(item.get("last_name") or "").strip()
        name = " ".join(part for part in (first, last) if part).strip()
        if not name:
            name = str(item.get("name") or "").strip()
        screen_name = str(item.get("screen_name") or "").strip().lstrip("@")
        phone = str(item.get("mobile_phone") or item.get("home_phone") or "").strip()
        city = item.get("city")
        city_name = str(city.get("title") or "").strip() if isinstance(city, dict) else ""
        return {
            "name": name,
            "screen_name": screen_name,
            "phone": phone,
            "city": city_name,
        }

    def get_user_name(self, user_id: str) -> str:
        return self.get_user_profile(user_id).get("name", "")


class MockVkAdapter(VkBotAdapter):
    """Network-free adapter for tests and local development."""

    def __init__(self) -> None:
        super().__init__(token="", group_id="mock")

    def send_text(self, external_id: str, text: str, *, reply_to: str = "", random_id: int | None = None) -> SendResult:
        return SendResult.mock(f"vk-mock-{uuid.uuid4().hex[:12]}")

    def verify_callback(self, secret: str, configured_secret: str) -> bool:
        return True

    def get_long_poll_server(self) -> dict[str, Any]:
        return {"server": "", "key": "", "ts": "0"}

    def check_long_poll(self, *, server: str, key: str, ts: str, wait: int = 25) -> dict[str, Any]:
        return {"ts": ts, "updates": []}

    def get_user_profile(self, user_id: str) -> dict[str, str]:
        return {}

    def get_user_name(self, user_id: str) -> str:
        return ""
