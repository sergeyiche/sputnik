"""Shared HTML email template for every «Спутник» notification.

All transactional letters are rendered from the same base template
(:func:`render_email`), so the brand look stays in one place. The design
tokens and typography are inherited from the landing page
(``apps/landing/index.html``): paper background, white card, orange pill
buttons, Georgia headings and the orange horizontal logo.
"""

from __future__ import annotations

import html
from pathlib import Path
from typing import Sequence

# --- Design tokens from the landing page (apps/landing/index.html) ---
INK = "#2a241c"
MUTED = "#6b6258"
PAPER = "#fff7f0"
CARD = "#ffffff"
LINE = "#f0e3d2"
ACCENT = "#f57223"
ACCENT_DEEP = "#b8561a"
ACCENT_HOVER = "#d8641f"
ACCENT_SOFT = "#fef1e9"
FAINT = "#a69a8f"

FONT = 'system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif'
SERIF = 'Georgia, "Times New Roman", serif'

SITE_NAME = "Спутник"
SITE_URL = "https://spootnik.online"
CONTACT_EMAIL = "privet@spootnik.online"

# Logo embedded into every letter as an inline (Content-ID) image.
LOGO_CID = "sputnik-logo"
LOGO_FILENAME = "sputnik-logo-horizontal.png"
_LOGO_PATH = Path(__file__).resolve().parent / "assets" / LOGO_FILENAME


def load_logo_png() -> bytes | None:
    """Read the logo PNG once; ``None`` when the asset is unavailable."""
    try:
        return _LOGO_PATH.read_bytes()
    except OSError:
        return None


def _h(value: str) -> str:
    return html.escape(value, quote=True)


# --- Content helpers (builders pass pre-escaped HTML into render_email) ---


def paragraph(text: str) -> str:
    """One escaped paragraph."""
    return f'<p style="margin:0 0 14px;color:{INK};font-size:16px;line-height:1.55;">{_h(text)}</p>'


def text_block(text: str) -> str:
    """Escaped text: blank lines split paragraphs, single breaks become ``<br>``."""
    paragraphs: list[str] = []
    for chunk in (text or "").split("\n\n"):
        lines = [_h(line) for line in chunk.split("\n") if line]
        if lines:
            paragraphs.append("<br />".join(lines))
    return "".join(
        f'<p style="margin:0 0 14px;color:{INK};font-size:16px;line-height:1.55;">{body}</p>'
        for body in paragraphs
    )


def button(label: str, url: str, *, primary: bool = True) -> str:
    """Orange pill button, like the landing ``.btn``."""
    background = ACCENT if primary else CARD
    color = "#ffffff" if primary else INK
    border = f"1.5px solid {ACCENT}" if not primary else "0"
    return (
        f'<table role="presentation" cellpadding="0" cellspacing="0" style="margin:4px 0;">'
        f"<tr><td align=\"center\" style=\"border-radius:999px;background:{background};border:{border};\">"
        f'<a href="{_h(url)}" class="btn" style="display:inline-block;padding:14px 28px;'
        f"font-family:{FONT};font-weight:600;font-size:16px;line-height:1.2;color:{color};"
        f"text-decoration:none;border-radius:999px;"
        f"mso-padding-alt:0;\">{_h(label)}</a>"
        f"</td></tr></table>"
    )


def link_hint(url: str) -> str:
    """Small muted copy of the link for clients that hide buttons."""
    return (
        f'<p style="margin:14px 0 0;color:{MUTED};font-size:13px;line-height:1.5;'
        f'word-break:break-all;"><a href="{_h(url)}" style="color:{ACCENT_DEEP};'
        f"text-decoration:underline;\">{_h(url)}</a></p>"
    )


def _button_row(actions_html: str) -> str:
    return (
        f'<tr><td style="padding:22px 40px 6px;" align="center">{actions_html}</td></tr>'
    )


_SIGNATURE = (
    f'<p style="margin:26px 0 0;color:{INK};font-size:16px;line-height:1.55;">'
    "С уважением,<br /><strong>команда «Спутник»</strong></p>"
)


def render_email(
    *,
    preheader: str,
    title: str,
    greeting: str,
    body_html: str,
    actions_html: str = "",
    footer_note: str = "",
    signature_html: str = _SIGNATURE,
) -> str:
    """Base template: one card with the logo, title, greeting, content and signature.

    ``body_html``, ``actions_html`` and ``footer_note`` are pre-escaped HTML
    fragments built with :func:`paragraph`, :func:`text_block`, :func:`button`
    and :func:`link_hint`.
    """
    note_row = (
        f'<tr><td style="padding:8px 40px 0;color:{MUTED};font-size:14px;line-height:1.55;">'
        f"{footer_note}</td></tr>"
        if footer_note
        else ""
    )
    signature_row = (
        f'<tr><td style="padding:0 40px 34px;">{signature_html}</td></tr>'
    )
    return f"""<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<meta name="color-scheme" content="light" />
<meta name="supported-color-schemes" content="light" />
<title>{_h(title)} — {SITE_NAME}</title>
<style>
  a.btn:hover {{ background: {ACCENT_HOVER} !important; }}
</style>
</head>
<body style="margin:0;padding:0;background:{PAPER};font-family:{FONT};">
<div style="display:none;max-height:0;max-width:0;overflow:hidden;opacity:0;mso-hide:all;">{_h(preheader)}</div>
<table role="presentation" cellpadding="0" cellspacing="0" width="100%" style="background:{PAPER};">
  <tr>
    <td align="center" style="padding:36px 12px;">
      <table role="presentation" cellpadding="0" cellspacing="0" width="560"
             style="width:560px;max-width:100%;background:{CARD};border:1px solid {LINE};border-radius:20px;">
        <tr>
          <td align="center" style="padding:34px 40px 10px;">
            <img src="cid:{LOGO_CID}" width="196" height="102" alt="Спутник"
                 style="display:block;width:196px;max-width:100%;height:auto;border:0;outline:none;text-decoration:none;" />
          </td>
        </tr>
        <tr>
          <td style="padding:14px 40px 0;">
            <h1 style="margin:0 0 10px;font-family:{SERIF};font-weight:700;font-size:27px;line-height:1.2;color:{INK};">{_h(title)}</h1>
          </td>
        </tr>
        <tr>
          <td style="padding:6px 40px 0;color:{INK};font-size:16px;line-height:1.55;">
            <p style="margin:0 0 14px;">{_h(greeting)}</p>
          </td>
        </tr>
        <tr>
          <td style="padding:2px 40px 0;">{body_html}</td>
        </tr>
        {_button_row(actions_html) if actions_html else ""}
        {note_row}
        {signature_row}
      </table>
      <table role="presentation" cellpadding="0" cellspacing="0" width="560" style="width:560px;max-width:100%;">
        <tr>
          <td align="center" style="padding:18px 12px 8px;color:{FAINT};font-size:12px;line-height:1.6;">
            ИИ-ассистент «{SITE_NAME}» ·
            <a href="{SITE_URL}" style="color:{ACCENT_DEEP};text-decoration:underline;">{SITE_URL.replace("https://", "")}</a> ·
            <a href="mailto:{CONTACT_EMAIL}" style="color:{ACCENT_DEEP};text-decoration:underline;">{CONTACT_EMAIL}</a>
          </td>
        </tr>
      </table>
    </td>
  </tr>
</table>
</body>
</html>
"""


# --- Concrete letters ---------------------------------------------------------


def confirm_email_html(*, org_name: str, confirm_url: str) -> str:
    """Letter sent after the landing application form: confirm the mailbox."""
    body = paragraph(
        "Вы оставили заявку на подключение ИИ-ассистента «Спутник» к сайту организации. "
        "Чтобы продолжить — выбрать адрес поддомена, задать пароль кабинета и настроить "
        "виджет — подтвердите адрес почты."
    ) + paragraph(
        "Кнопка действует 24 часа. Ссылку можно открывать снова, пока заявка не отправлена."
    )
    return render_email(
        preheader="Подтвердите email, чтобы продолжить заявку на «Спутник»",
        title="Подтвердите Email",
        greeting=f"Здравствуйте, {org_name}!",
        body_html=body,
        actions_html=button("Подтвердить Email", confirm_url) + link_hint(confirm_url),
        footer_note="Если вы не оставляли заявку на «Спутник», ничего делать не нужно — "
        "письмо можно проигнорировать.",
    )


def confirm_email_text(*, org_name: str, confirm_url: str) -> str:
    """Plain-text fallback for the same letter."""
    return (
        f"Здравствуйте, {org_name}!\n\n"
        "Вы оставили заявку на подключение ИИ-ассистента «Спутник» к сайту организации. "
        "Чтобы продолжить — выбрать адрес поддомена, задать пароль кабинета и настроить "
        "виджет — подтвердите адрес почты.\n\n"
        f"Подтвердить Email: {confirm_url}\n\n"
        "Кнопка действует 24 часа. Ссылку можно открывать снова, пока заявка не отправлена.\n\n"
        "Если вы не оставляли заявку на «Спутник», ничего делать не нужно.\n\n"
        "С уважением,\n"
        "команда «Спутник»\n"
    )


def password_reset_html(*, minutes: int, reset_url: str) -> str:
    body = paragraph(f"Чтобы задать новый пароль кабинета Спутник, нажмите кнопку. Ссылка действует {minutes} мин.")
    return render_email(
        preheader="Восстановление пароля кабинета Спутник",
        title="Восстановление пароля",
        greeting="Здравствуйте!",
        body_html=body,
        actions_html=button("Задать новый пароль", reset_url) + link_hint(reset_url),
        footer_note="Если вы не запрашивали восстановление пароля, ничего делать не нужно.",
    )


def password_reset_text(*, minutes: int, reset_url: str) -> str:
    return (
        "Здравствуйте.\n\n"
        f"Чтобы задать новый пароль кабинета Спутник, откройте ссылку (она действует {minutes} мин.):\n\n"
        f"{reset_url}\n\n"
        "Если вы не запрашивали восстановление, ничего делать не нужно.\n\n"
        "С уважением,\n"
        "команда «Спутник»\n"
    )


def sandbox_access_html(*, email: str, password: str, site_url: str, admin_url: str) -> str:
    body = paragraph(
        "Вам открыт временный доступ в песочницу платформы «Спутник» — демонстрационный "
        "кабинет ИИ-ассистента. Внутри готовый пример из проекта Oracool: ассистент по "
        "болезни Паркинсона с базой знаний, системным промптом и виджетом на демо-сайте."
    )
    body += (
        f'<table role="presentation" cellpadding="0" cellspacing="0" width="100%" '
        f'style="margin:6px 0 16px;background:{ACCENT_SOFT};border:1px solid {LINE};border-radius:14px;">'
        f"<tr><td style=\"padding:16px 20px;font-size:15px;line-height:1.7;color:{INK};\">"
        f'<strong>Логин (email):</strong> {_h(email)}<br />'
        f"<strong>Пароль:</strong> {_h(password)}"
        f"</td></tr></table>"
    )
    body += paragraph(
        "Как начать: откройте админ-панель и войдите с логином и паролем выше, затем "
        "проверьте ассистента на демо-сайте. Пошаговая инструкция — во вложенном PDF."
    )
    actions = button("Открыть админ-панель", admin_url) + button("Демо-сайт с виджетом", site_url, primary=False)
    return render_email(
        preheader="Доступ к песочнице «Спутник»: логин и пароль внутри",
        title="Песочница «Спутник» готова",
        greeting="Здравствуйте!",
        body_html=body,
        actions_html=actions,
        footer_note="В песочнице можно менять всё; её содержимое восстанавливается к исходному "
        "состоянию, поэтому экспериментируйте смело.",
    )


def sandbox_access_text(*, email: str, password: str, site_url: str, admin_url: str) -> str:
    return (
        "Здравствуйте.\n\n"
        "Вам открыт временный доступ в песочницу платформы «Спутник» — демонстрационный "
        "кабинет ИИ-ассистента. Внутри готовый пример из проекта Oracool: ассистент по "
        "болезни Паркинсона с базой знаний, системным промптом и виджетом на демо-сайте.\n\n"
        "Как начать:\n"
        "1. Откройте админ-панель: " + admin_url + "\n"
        "2. Войдите: логин (email) — " + email + ", пароль — " + password + "\n"
        "3. Проверьте ассистента на демо-сайте: " + site_url + "\n"
        "4. Попробуйте поменять промпт, загрузить свой документ и настроить виджет — "
        "пошаговая инструкция во вложенном PDF.\n\n"
        "Админ-панель: " + admin_url + "\n"
        "Демо-сайт с виджетом: " + site_url + "\n\n"
        "В песочнице можно менять всё; её содержимое восстанавливается к исходному "
        "состоянию, поэтому экспериментируйте смело.\n\n"
        "С уважением,\n"
        "команда «Спутник»\n"
    )


def contact_request_html(*, body_text: str) -> str:
    """Notification to the organization staff, composed from the assistant's text."""
    return render_email(
        preheader="Новое обращение передано ассистентом «Спутник»",
        title="Новое обращение",
        greeting="Здравствуйте!",
        body_html=text_block(body_text),
    )


def main_preview() -> Sequence[str]:
    """Render previews of all letters; used by the dev script and tests."""
    return [
        confirm_email_html(org_name="Фонд «Движение — жизнь»", confirm_url="https://spootnik.online/onboarding/?token=test"),
        password_reset_html(minutes=30, reset_url="https://acme.spootnik.online/admin/#reset=test"),
        sandbox_access_html(
            email="demo@spootnik.online",
            password="demo-pass",
            site_url="https://sandbox.spootnik.online/",
            admin_url="https://sandbox.spootnik.online/admin/",
        ),
        contact_request_html(
            body_text="Сообщение сформировано ассистентом «Спутник» автоматически.\n\n"
            "Имя: Анна\nТелефон: +7 999 123-45-67\n\nКраткое резюме:\nПросит перезвонить."
        ),
    ]
