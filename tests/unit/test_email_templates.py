"""Shared email template: brand blocks, escaping and the HTML mailer paths."""

from __future__ import annotations

import pytest

from packages.integrations.mailtrap.client import MailAttachment, MailtrapMailer
from packages.integrations.mailtrap.emails import (
    ACCENT,
    LOGO_CID,
    confirm_email_html,
    confirm_email_text,
    contact_request_html,
    password_reset_html,
    sandbox_access_html,
)


def test_confirm_email_has_brand_blocks() -> None:
    html = confirm_email_html(
        org_name="Фонд «Движение — жизнь»",
        confirm_url="https://spootnik.online/onboarding/?token=abc",
    )
    assert f"src=\"cid:{LOGO_CID}\"" in html
    assert "alt=\"Спутник\"" in html
    assert "Подтвердите Email" in html
    assert "Здравствуйте, Фонд «Движение — жизнь»!" in html
    assert '>Подтвердить Email</a>' in html
    assert 'href="https://spootnik.online/onboarding/?token=abc"' in html
    assert "команда «Спутник»" in html
    assert "spootnik.online" in html
    # Landing design tokens inside the template.
    assert ACCENT in html
    assert "#fff7f0" in html  # paper background


def test_confirm_email_escapes_organization_name() -> None:
    html = confirm_email_html(org_name='<script>alert("x")</script>', confirm_url="https://example.org/?t=1")
    assert "<script>alert" not in html
    assert "&lt;script&gt;" in html


def test_confirm_email_text_fallback() -> None:
    text = confirm_email_text(org_name="Фонд", confirm_url="https://example.org/?t=1")
    assert "Здравствуйте, Фонд!" in text
    assert "Подтвердить Email: https://example.org/?t=1" in text
    assert "команда «Спутник»" in text


def test_password_reset_html() -> None:
    html = password_reset_html(minutes=30, reset_url="https://acme.spootnik.online/admin/#reset=t")
    assert "Восстановление пароля" in html
    assert "действует 30 мин." in html
    assert '>Задать новый пароль</a>' in html


def test_sandbox_access_html() -> None:
    html = sandbox_access_html(
        email="demo@example.org",
        password="secret-pass",
        site_url="https://sandbox.example.org/",
        admin_url="https://sandbox.example.org/admin/",
    )
    assert "demo@example.org" in html
    assert "secret-pass" in html
    assert '>Открыть админ-панель</a>' in html
    assert '>Демо-сайт с виджетом</a>' in html


def test_contact_request_html_paragraphs_and_escaping() -> None:
    body = "Имя: <Анна>\nТелефон: +7 999 123-45-67\n\nРезюме:\nПросит перезвонить."
    html = contact_request_html(body_text=body)
    assert "Новое обращение" in html
    assert "&lt;Анна&gt;" in html
    assert "Просит перезвонить." in html
    assert "<br />" in html


def test_smtp_send_html_adds_related_logo(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    class FakeSmtp:
        def __init__(self, host: str, port: int, timeout: int = 10) -> None:
            captured["address"] = (host, port, timeout)

        def __enter__(self) -> "FakeSmtp":
            return self

        def __exit__(self, *_args: object) -> bool:
            return False

        def send_message(self, message: object) -> None:
            captured["message"] = message

    monkeypatch.setattr("smtplib.SMTP", FakeSmtp)
    sender = MailtrapMailer(
        api_key="",
        sender_email="noreply@spootnik.ru",
        sender_name="Спутник",
        use_sandbox=True,
        inbox_id="",
        transport="smtp",
        smtp_host="mailcatcher",
        smtp_port=1025,
    )
    html = confirm_email_html(org_name="Фонд", confirm_url="https://example.org/?t=1")
    sender.send(to_email="info@fondparkinson.ru", subject="Тема", text="Текст", html=html)

    message = captured["message"]
    alternative = (
        message
        if message.get_content_type() == "multipart/alternative"
        else next(part for part in message.iter_parts() if part.get_content_type() == "multipart/alternative")
    )
    related = next(part for part in alternative.iter_parts() if part.get_content_type() == "multipart/related")
    children = list(related.iter_parts())
    assert [part.get_content_type() for part in children] == ["text/html", "image/png"]
    image = children[1]
    assert image["Content-ID"] == LOGO_CID  # serialized as <sputnik-logo>
    assert image.get_content_disposition() == "inline"
    assert message.get_body(preferencelist=("plain",)).get_content() == "Текст\n"


def test_mailtrap_send_html_adds_inline_logo(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    class Address:
        def __init__(self, email: str, name: str | None = None) -> None:
            self.email = email
            self.name = name

    class Attachment:
        def __init__(self, *, content, filename, mimetype=None, disposition=None, content_id=None) -> None:
            captured.setdefault("attachments", []).append(
                {
                    "content": content,
                    "filename": filename,
                    "mimetype": mimetype,
                    "disposition": disposition,
                    "content_id": content_id,
                }
            )

    class Disposition:
        INLINE = "inline"
        ATTACHMENT = "attachment"

    class Mail:
        def __init__(self, **kwargs: object) -> None:
            captured["mail"] = kwargs

    class Client:
        def __init__(self, **kwargs: object) -> None:
            captured["client"] = kwargs

        def send(self, message: object) -> None:
            captured["sent"] = message

    monkeypatch.setitem(
        __import__("sys").modules,
        "mailtrap",
        type(
            "mailtrap",
            (),
            {"Address": Address, "Mail": Mail, "MailtrapClient": Client, "Attachment": Attachment, "Disposition": Disposition},
        ),
    )
    sender = MailtrapMailer(
        api_key="token",
        sender_email="noreply@spootnik.ru",
        sender_name="Спутник",
        use_sandbox=True,
        inbox_id="42",
    )
    html = confirm_email_html(org_name="Фонд", confirm_url="https://example.org/?t=1")
    sender.send(
        to_email="owner@acme.org",
        subject="Тема",
        text="Текст",
        html=html,
        attachments=[MailAttachment(filename="dialog.txt", content="диалог".encode("utf-8"))],
    )

    mail = captured["mail"]
    assert mail["html"] == html
    assert mail["text"] == "Текст"
    inline = [item for item in captured["attachments"] if item["content_id"] == LOGO_CID]
    assert len(inline) == 1
    assert inline[0]["disposition"] == "inline"
    assert inline[0]["mimetype"] == "image/png"
    assert inline[0]["filename"] == "sputnik-logo-horizontal.png"
    regular = [item for item in captured["attachments"] if item["content_id"] != LOGO_CID]
    assert len(regular) == 1
    assert regular[0]["filename"] == "dialog.txt"
