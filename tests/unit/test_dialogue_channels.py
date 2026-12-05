"""Messages carry a delivery channel; sessions aggregate channels and can be filtered."""

from __future__ import annotations

from pathlib import Path

from packages.dialogue.store import DialogueStore


def test_channel_round_trip_and_filter(tmp_path: Path) -> None:
    store = DialogueStore(tmp_path / "platform.db")
    sid = store.record_exchange(
        "sess-channel-0001",
        tenant_id=1,
        user_text="Вопрос из виджета",
        answer_text="Ответ в виджете",
        sources=[],
        topic="Вопрос",
        channel="widget",
    )
    assistant_id = store.record_assistant_message(
        sid,
        tenant_id=1,
        text="Привет из MAX",
        channel="max",
    )
    assert assistant_id is not None
    loaded = store.get(sid, tenant_id=1)
    assert loaded is not None
    assert [item.channel for item in loaded.messages] == ["widget", "widget", "max"]
    assert loaded.messages[-1].id == assistant_id

    page, _ = store.list_sessions(tenant_id=1)
    assert page[0].channels == ["widget", "max"]
    assert page[0].last_channel == "max"

    widget_page, _ = store.list_sessions(tenant_id=1, channel="widget")
    assert [item.session_id for item in widget_page] == [sid]
    max_page, _ = store.list_sessions(tenant_id=1, channel="max")
    assert [item.session_id for item in max_page] == [sid]
    sms_page, _ = store.list_sessions(tenant_id=1, channel="sms")
    assert sms_page == []


def test_inbound_message_updates_last_user_without_assistant(tmp_path: Path) -> None:
    store = DialogueStore(tmp_path / "platform.db")
    message_id = store.record_user_message(
        "sess-inbound-0001",
        tenant_id=1,
        text="Сообщение из MAX",
        channel="max",
        topic="MAX",
    )
    assert message_id is not None
    activity = store.recent_sessions(since="2000-01-01T00:00:00+00:00")
    assert len(activity) == 1
    assert activity[0].last_user_id == message_id
    assert activity[0].last_user_channel == "max"
