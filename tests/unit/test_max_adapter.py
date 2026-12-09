"""MAX Bot API normalization and mock transport."""

from __future__ import annotations

from packages.messaging.max.adapter import MaxBotAdapter, MockMaxAdapter


def test_parse_bot_started_with_deep_link_payload() -> None:
    adapter = MaxBotAdapter(token="token")
    update = adapter.parse_update(
        {
            "update_type": "bot_started",
            "timestamp": 1,
            "chat_id": 10,
            "user": {"user_id": 20, "name": "Анна", "username": "anna"},
            "payload": "token-123",
        }
    )
    assert update is not None
    assert update.kind == "started"
    assert update.external_id == "20"
    assert update.external_chat_id == "10"
    assert update.payload == "token-123"
    assert update.user_name == "Анна"


def test_parse_message_created() -> None:
    adapter = MaxBotAdapter(token="token")
    update = adapter.parse_update(
        {
            "update_type": "message_created",
            "chat_id": 10,
            "message": {
                "sender": {"user_id": 20},
                "recipient": {"chat_id": 10},
                "body": {"mid": "mid-1", "text": "Привет"},
            },
        }
    )
    assert update is not None
    assert update.kind == "message"
    assert update.external_id == "20"
    assert update.external_chat_id == "10"
    assert update.external_message_id == "mid-1"
    assert update.text == "Привет"


def test_webhook_secret_and_mock_transport() -> None:
    adapter = MaxBotAdapter(token="token")
    assert adapter.verify_webhook({"x-max-bot-api-secret": "s3cret"}, "s3cret")
    assert not adapter.verify_webhook({"x-max-bot-api-secret": "bad"}, "s3cret")
    mock = MockMaxAdapter()
    result = mock.send_text("20", "Привет")
    assert result.ok and result.status == "mock_sent"
    assert result.external_message_id.startswith("mock-")
