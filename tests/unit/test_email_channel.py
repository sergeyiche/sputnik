"""Email channel: MIME parsing, sync state and the inbound answer path."""

from __future__ import annotations

from pathlib import Path

import pytest
from email.message import EmailMessage
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

from apps.api.app.api.routes import care as care_module
from packages.care import email_worker
from packages.care.store import CareStore
from packages.dialogue.store import DialogueStore
from packages.messaging.email.adapter import EmailAdapter, EmailInbound, MockEmailAdapter, parse_email
from packages.platform.store import PlatformStore
from packages.rag.pipeline import RAGResponse
from packages.skills.seeds import HELP_WORKFLOW_SKILLS


def _raw(*, body: str = "Здравствуйте!\n\n> цитата\nВопрос про подключение.", auto: bool = False) -> bytes:
    message = EmailMessage()
    message["From"] = "Анна <anna@example.com>"
    message["To"] = "privet@spootnik.online"
    message["Subject"] = "Вопрос о подключении"
    message["Message-ID"] = "<m1@example.com>"
    message["In-Reply-To"] = "<m0@example.com>"
    message["References"] = "<m0@example.com>"
    if auto:
        message["Auto-Submitted"] = "auto-replied"
    message.set_content(body)
    return message.as_bytes()


def test_parse_email_headers_and_quoted_body() -> None:
    parsed = parse_email(_raw(), uid="10")
    assert parsed is not None
    assert parsed.from_email == "anna@example.com"
    assert parsed.from_name == "Анна"
    assert parsed.subject == "Вопрос о подключении"
    assert parsed.message_id == "<m1@example.com>"
    assert parsed.in_reply_to == "<m0@example.com>"
    assert parsed.references == "<m0@example.com>"
    assert "Здравствуйте!" in parsed.text
    assert "цитата" not in parsed.text
    assert parsed.auto is False


def test_parse_email_marks_auto_replies() -> None:
    parsed = parse_email(_raw(auto=True), uid="11")
    assert parsed is not None
    assert parsed.auto is True


def test_email_adapter_requires_transport_configuration() -> None:
    assert EmailAdapter(address="a@b.c", smtp_host="", imap_host="").configured is False
    assert EmailAdapter(
        address="a@b.c",
        smtp_host="smtp.yandex.ru",
        from_address="a@b.c",
        imap_host="imap.yandex.ru",
        imap_username="a@b.c",
        imap_password="secret",
    ).configured is True


def test_mail_sync_state_roundtrip(tmp_path: Path) -> None:
    platform = PlatformStore(tmp_path / "platform.db")
    tenant = platform.register(slug="acme", name="Acme", email="a@acme.org", password="secret123")
    platform.approve(tenant.id, prompt_path=str(tmp_path / "prompt.md"))
    care = CareStore(tmp_path / "platform.db")
    account = care.create_account(
        key="mail-acme", provider="email", tenant_id=tenant.id, status="active", mode="mock"
    )
    assert care.get_mail_state(account.id) == ("", 0)
    care.set_mail_state(account.id, uidvalidity="42", last_uid=7)
    assert care.get_mail_state(account.id) == ("42", 7)


@pytest.fixture()
def email_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    platform = PlatformStore(tmp_path / "platform.db")
    tenant = platform.register(slug="acme", name="Acme", email="a@acme.org", password="secret123")
    platform.approve(tenant.id, prompt_path=str(tmp_path / "prompt.md"))
    dialogue = DialogueStore(tmp_path / "platform.db")
    care = CareStore(tmp_path / "platform.db")
    care.update_settings(tenant.id, enabled=True, shadow_mode=False)
    account = care.create_account(
        key="mail-acme",
        provider="email",
        tenant_id=tenant.id,
        status="active",
        mode="mock",
        config={"address": "privet@spootnik.online"},
    )
    care.create_tenant_channel(
        tenant_id=tenant.id,
        account_id=account.id,
        channel="email",
        address="privet@spootnik.online",
        enabled=True,
    )

    class _Prompt:
        def active_text(self):
            return "Ты — Спутник."

        def active_meta(self):
            return {"mode": "default", "version_id": None, "created_at": None}

    class _Rag:
        llm = None

        def query(self, question, history=None, **kwargs):
            return RAGResponse(answer="Ответ RAG для почты.", sources=[], chunks_used=1)

    monkeypatch.setattr(care_module, "get_rag_pipeline", lambda: _Rag())
    monkeypatch.setattr(care_module, "get_system_prompt_store", lambda: _Prompt())
    monkeypatch.setattr(care_module, "get_platform_store", lambda: platform)
    monkeypatch.setattr(email_worker, "get_platform_store", lambda: platform)
    adapter = MockEmailAdapter("privet@spootnik.online")
    monkeypatch.setattr(email_worker, "email_adapter_for", lambda account: adapter)
    return platform, tenant, dialogue, care, account, adapter


def _inbound(message_id: str, text: str, *, subject: str = "Вопрос") -> EmailInbound:
    return EmailInbound(
        message_id=message_id,
        in_reply_to="",
        references="",
        from_email="anna@example.com",
        from_name="Анна",
        subject=subject,
        text=text,
        date="",
        uid="1",
    )


def test_first_email_gets_welcome_and_answer_then_reuses_thread(email_env) -> None:
    _, tenant, dialogue, care, account, adapter = email_env
    email_worker._process_message(
        account,
        _inbound("<m1@example.com>", "Как подключить Спутник?"),
        care=care,
        dialogue=dialogue,
    )
    thread = care.thread_by_external(
        tenant_id=tenant.id, channel="email", external_id="anna@example.com", account_id=account.id
    )
    assert thread is not None
    loaded = dialogue.get(thread.dialogue_session_id, tenant_id=tenant.id)
    assert loaded is not None
    assert loaded.messages[-1].channel == "email"
    assert "Ответ RAG для почты" in loaded.messages[-1].content
    assert len(adapter.sent) == 1
    sent = adapter.sent[0]
    assert sent["to"] == "anna@example.com"
    assert sent["subject"] == "Re: Вопрос"
    assert sent["in_reply_to"] == "<m1@example.com>"
    assert "Спасибо за письмо" in sent["text"]

    email_worker._process_message(
        account,
        _inbound("<m2@example.com>", "Ещё вопрос"),
        care=care,
        dialogue=dialogue,
    )
    thread_again = care.thread_by_external(
        tenant_id=tenant.id, channel="email", external_id="anna@example.com", account_id=account.id
    )
    assert thread_again is not None
    assert thread_again.id == thread.id
    assert len(adapter.sent) == 2
    assert "Спасибо за письмо" not in adapter.sent[1]["text"]


def test_email_uses_onboarding_workflow(email_env) -> None:
    platform, tenant, dialogue, care, account, adapter = email_env
    platform.create_skill(tenant.id, HELP_WORKFLOW_SKILLS[0])
    email_worker._process_message(
        account,
        _inbound("<m-workflow@example.com>", "Как подключить Спутник?"),
        care=care,
        dialogue=dialogue,
    )
    assert len(adapter.sent) == 1
    assert "Ответ RAG для почты" in adapter.sent[0]["text"]
    assert "специалисту по подключению" in adapter.sent[0]["text"]


def test_parse_email_marks_dmarc_reports_as_auto() -> None:
    message = MIMEMultipart("report", report_type="dmarc")
    message["From"] = "dmarc-noreply@example.com"
    message["To"] = "dmarc@spootnik.online"
    message["Subject"] = "Report domain: spootnik.online"
    message["Message-ID"] = "<report@example.com>"
    message.attach(MIMEText("aggregate report", "plain"))
    parsed = parse_email(message.as_bytes(), uid="20")
    assert parsed is not None
    assert parsed.auto is True


def test_parse_email_unfolds_reply_headers() -> None:
    raw = (
        b"From: Anna <anna@example.com>\r\n"
        b"To: privet@spootnik.online\r\n"
        b"Subject: Re: =?UTF-8?B?0KLQtdGB0YI=?=\r\n\tcontinued\r\n"
        b"Message-ID: <m3@example.com>\r\n"
        b"In-Reply-To: <m2@example.com>\r\n"
        b"References: <m1@example.com>\r\n\t<m2@example.com>\r\n"
        b"\r\nBody\r\n"
    )
    parsed = parse_email(raw, uid="30")
    assert parsed is not None
    assert "\r" not in parsed.subject and "\n" not in parsed.subject
    assert "\r" not in parsed.references and "\n" not in parsed.references


def test_send_text_sanitizes_folded_headers(monkeypatch) -> None:
    from packages.messaging.email.adapter import EmailAdapter

    class _FakeSMTP:
        def __init__(self):
            self.message = None

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def starttls(self):
            pass

        def login(self, username, password):
            pass

        def send_message(self, message):
            self.message = message

    smtp = _FakeSMTP()
    adapter = EmailAdapter(
        address="privet@spootnik.online",
        smtp_host="smtp.example",
        from_address="privet@spootnik.online",
        imap_host="imap.example",
        imap_username="privet@spootnik.online",
        imap_password="secret",
    )
    monkeypatch.setattr(adapter, "_smtp", lambda: smtp)
    monkeypatch.setattr(adapter, "_append_sent", lambda message: None)
    result = adapter.send_text(
        "client@example.com",
        "Answer",
        subject="Re: a\r\nb",
        in_reply_to="<a@example.com>\r\n <b@example.com>",
        references="<a@example.com>\r\n\t<b@example.com>",
    )
    assert result.ok
    assert smtp.message is not None
    assert "\r" not in smtp.message["Subject"] and "\n" not in smtp.message["Subject"]
    assert "\r" not in smtp.message["References"] and "\n" not in smtp.message["References"]
