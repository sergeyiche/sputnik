"""VK callback normalization, secret check and mock transport."""

from __future__ import annotations

from packages.messaging.vk.adapter import MockVkAdapter, VkBotAdapter


def test_parse_message_new_with_ref() -> None:
    adapter = VkBotAdapter(token="token", group_id="123")
    update = adapter.parse_update(
        {
            "type": "message_new",
            "event_id": "evt-1",
            "group_id": "123",
            "object": {
                "message": {
                    "from_id": 42,
                    "peer_id": 42,
                    "id": 7,
                    "text": "Привет",
                    "ref": "token-abc",
                    "date": 1790000000,
                }
            },
        }
    )
    assert update is not None
    assert update.kind == "message"
    assert update.external_id == "42"
    assert update.external_chat_id == "42"
    assert update.external_message_id == "7"
    assert update.ref == "token-abc"
    assert update.event_id == "evt-1"


def test_parse_allow_and_deny() -> None:
    adapter = VkBotAdapter(token="token", group_id="123")
    allow = adapter.parse_update(
        {"type": "message_allow", "event_id": "evt-2", "group_id": "123", "object": {"user_id": 42, "key": "k"}}
    )
    deny = adapter.parse_update(
        {"type": "message_deny", "event_id": "evt-3", "group_id": "123", "object": {"user_id": 42}}
    )
    assert allow is not None and allow.kind == "allow" and allow.ref == "k"
    assert deny is not None and deny.kind == "deny"


def test_secret_and_mock() -> None:
    adapter = VkBotAdapter(token="token")
    assert adapter.verify_callback("s3cret", "s3cret")
    assert not adapter.verify_callback("bad", "s3cret")
    mock = MockVkAdapter()
    result = mock.send_text("42", "Привет")
    assert result.ok and result.status == "mock_sent"
    assert result.external_message_id.startswith("vk-mock-")


def test_vk_profile_fields(monkeypatch) -> None:
    adapter = VkBotAdapter(token="token", group_id="123")
    monkeypatch.setattr(
        adapter,
        "call",
        lambda method, **params: [
            {
                "first_name": "Анна",
                "last_name": "Иванова",
                "screen_name": "anna",
                "mobile_phone": "+7 999 123-45-67",
                "city": {"title": "Москва"},
            }
        ],
    )
    profile = adapter.get_user_profile("42")
    assert profile["name"] == "Анна Иванова"
    assert profile["screen_name"] == "anna"
    assert profile["phone"] == "+7 999 123-45-67"
    assert profile["city"] == "Москва"
