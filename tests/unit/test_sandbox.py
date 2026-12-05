"""Onboarding queue and the ognivo sandbox hand-off."""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from apps.api.app import deps
from apps.api.app.api.routes import platform as platform_routes
from apps.api.app.config import settings
from apps.api.app.main import app
from packages.platform.sandbox import generate_sandbox_password
from packages.platform.store import (
    PlatformError,
    PlatformStore,
    SANDBOX_GREETING,
    SANDBOX_TENANT_NAME,
    SANDBOX_WIDGET_DESCRIPTION,
    SANDBOX_WIDGET_TITLE,
)
from packages.security.admin_auth import AdminAuthService
from tests.unit.onboarding import RecordingMailer, application_token

_PASSWORD = re.compile(r"^[a-z0-9]{4}(-[a-z0-9]{4}){2}$")


def _signup(client: TestClient, mailer: RecordingMailer, *, email: str, name: str, phone: str) -> str:
    registered = client.post(
        "/v1/platform/register",
        json={"name": name, "phone": phone, "email": email, "consent": True, "website": ""},
    )
    assert registered.status_code == 200, registered.text
    return application_token(mailer.messages[-1]["text"])


def _sandbox_tenant(store: PlatformStore) -> None:
    if store.get_by_slug("ognivo") is None:
        store.ensure_active(
            slug="ognivo",
            name="Огниво",
            email="sandbox@example.com",
            password="secret123",
            collection_name="tenant_ognivo",
            prompt_path="",
        )


def test_onboarding_queue_filters_by_email_and_submission(tmp_path: Path) -> None:
    store = PlatformStore(tmp_path / "platform.db")
    _sandbox_tenant(store)

    store.start_signup(name="Без почты", phone="+79990001122", email="a@example.com", ttl_seconds=3600, consent=True)
    assert store.list_onboarding() == []

    verified = store.start_signup(name="Фонд А", phone="+7 999 000-11-22", email="b@example.com", ttl_seconds=3600, consent=True)
    store.open_signup(verified.token)
    leads = store.list_onboarding()
    assert [lead.email for lead in leads] == ["b@example.com"]
    lead = leads[0]
    assert lead.name == "Фонд А"
    assert lead.phone == "+7 999 000-11-22"
    assert lead.step == "organization"
    assert lead.expired is False
    assert lead.sandbox_grants == 0
    assert store.get_onboarding_lead(lead.signup_id) is not None

    done = store.start_signup(name="Фонд Б", phone="+79990001133", email="c@example.com", ttl_seconds=3600, consent=True)
    store.open_signup(done.token)
    store.save_signup_organization(done.token, slug="done-org", password="secret123")
    store.complete_signup(
        done.token,
        widget_title="Готово",
        widget_description="",
        primary_color="#fc7f03",
        prompt_path="/data/tenants/done-org/prompt_default.md",
    )
    assert [lead.email for lead in store.list_onboarding()] == ["b@example.com"]
    # The unverified application is the first signup row and stays invisible.
    assert store.get_onboarding_lead(1) is None


def test_reset_sandbox_restores_demo_state_and_credentials(tmp_path: Path) -> None:
    store = PlatformStore(tmp_path / "platform.db")
    _sandbox_tenant(store)
    issued = store.start_signup(name="Фонд А", phone="+79990001122", email="owner@acme.org", ttl_seconds=3600, consent=True)
    store.open_signup(issued.token)
    lead = store.list_onboarding()[0]

    first = store.reset_sandbox(
        signup_id=lead.signup_id,
        prompt_path="/data/tenants/ognivo/prompt_default.md",
        password="demo-pass-123",
    )
    assert first.slug == "ognivo"
    assert first.email == "owner@acme.org"
    assert first.password == "demo-pass-123"

    sandbox = store.get_by_slug("ognivo")
    assert sandbox is not None
    assert sandbox.name == SANDBOX_TENANT_NAME
    assert sandbox.status == "active"
    assert store.authenticate("owner@acme.org", "demo-pass-123") is not None
    assert store.authenticate("sandbox@example.com", "secret123") is None

    settings = store.settings_for(sandbox.id)
    assert settings.title == SANDBOX_WIDGET_TITLE
    assert settings.description == SANDBOX_WIDGET_DESCRIPTION
    assert settings.greeting == SANDBOX_GREETING
    assert settings.legal_notes
    assert settings.logo_name == ""

    # The Oracool demo is seeded: parkinson skills and starter questions.
    assert len(store.list_skills(sandbox.id)) > 0
    assert len(store.list_starter_questions(sandbox.id)) > 0

    # Applicant plays with the sandbox…
    store.add_starter_question(sandbox.id, "Мой собственный вопрос")
    store.record_usage(sandbox.id, questions=7, tokens_in=100, tokens_out=50)
    store.update_settings(
        sandbox.id,
        title="Сломанный заголовок",
        description="",
        primary_color="#112233",
        show_sources=False,
        greeting="",
        disclaimer="ю",
        legal_notes="",
    )
    store.create_skill(
        sandbox.id,
        {
            "name": "my-skill",
            "title": "Мой навык",
            "description": "Проверка",
            "body": "Тело навыка",
            "skill_type": "domain",
            "activation": "match",
        },
    )

    # …and the next grant restores everything.
    again = store.reset_sandbox(
        signup_id=lead.signup_id,
        prompt_path="/data/tenants/ognivo/prompt_default.md",
        password="demo-pass-456",
    )
    assert again.password == "demo-pass-456"
    restored = store.settings_for(sandbox.id)
    assert restored.title == SANDBOX_WIDGET_TITLE
    assert restored.primary_color == "#f57223"
    assert restored.show_sources is True
    assert restored.greeting == SANDBOX_GREETING
    questions = [item.text for item in store.list_starter_questions(sandbox.id)]
    assert questions and "Мой собственный вопрос" not in questions
    skills = [skill.name for skill in store.list_skills(sandbox.id)]
    assert skills and "my-skill" not in skills
    assert store.usage_between(sandbox.id, date(2020, 1, 1), date(2030, 1, 1)) == []
    assert store.list_onboarding()[0].sandbox_grants == 2


def test_reset_sandbox_rejects_unverified_and_finished(tmp_path: Path) -> None:
    store = PlatformStore(tmp_path / "platform.db")
    _sandbox_tenant(store)
    issued = store.start_signup(name="Фонд А", phone="+79990001122", email="owner@acme.org", ttl_seconds=3600, consent=True)
    row = issued.token
    with pytest.raises(PlatformError):
        store.reset_sandbox(signup_id=1, prompt_path="/p", password="demo-pass-123")

    store.open_signup(row)
    store.save_signup_organization(row, slug="acme", password="secret123")
    store.complete_signup(
        row,
        widget_title="Навигатор",
        widget_description="",
        primary_color="#fc7f03",
        prompt_path="/p",
    )
    with pytest.raises(PlatformError):
        store.reset_sandbox(signup_id=1, prompt_path="/p", password="demo-pass-123")


def test_sandbox_password_is_readable_and_unique() -> None:
    passwords = {generate_sandbox_password() for _ in range(20)}
    assert len(passwords) == 20
    assert all(_PASSWORD.fullmatch(password) for password in passwords)


def test_completing_onboarding_releases_the_sandbox_mailbox(tmp_path: Path) -> None:
    store = PlatformStore(tmp_path / "platform.db")
    _sandbox_tenant(store)
    issued = store.start_signup(name="Фонд А", phone="+79990001122", email="owner@acme.org", ttl_seconds=3600, consent=True)
    store.open_signup(issued.token)
    lead = store.list_onboarding()[0]
    store.reset_sandbox(signup_id=lead.signup_id, prompt_path="/p", password="demo-pass-123")
    assert store.get_by_slug("ognivo").email == "owner@acme.org"

    # The applicant finishes their real onboarding: the mailbox is detached
    # from the sandbox account and becomes the owner of the new organization.
    store.save_signup_organization(issued.token, slug="acme", password="secret123")
    tenant = store.complete_signup(
        issued.token,
        widget_title="Навигатор",
        widget_description="",
        primary_color="#fc7f03",
        prompt_path="/p",
    )
    assert tenant.slug == "acme"
    sandbox = store.get_by_slug("ognivo")
    assert sandbox is not None
    assert sandbox.email != "owner@acme.org"
    assert sandbox.email.endswith("@spootnik.local")
    assert store.authenticate("owner@acme.org", "secret123").slug == "acme"
    assert store.list_onboarding() == []


def test_expired_lead_can_reapply_while_sandbox_holds_the_mailbox(tmp_path: Path) -> None:
    store = PlatformStore(tmp_path / "platform.db")
    _sandbox_tenant(store)
    issued = store.start_signup(name="Фонд А", phone="+79990001122", email="owner@acme.org", ttl_seconds=3600, consent=True)
    store.open_signup(issued.token)
    store.reset_sandbox(signup_id=store.list_onboarding()[0].signup_id, prompt_path="/p", password="demo-pass-123")
    assert store.get_by_slug("ognivo").email == "owner@acme.org"

    # The onboarding link expires, and the applicant starts over with the
    # same mailbox: the sandbox account detaches to a placeholder.
    import sqlite3

    conn = sqlite3.connect(tmp_path / "platform.db")
    conn.execute(
        "UPDATE signups SET expires_at = '2000-01-01T00:00:00+00:00' WHERE email = ?",
        ("owner@acme.org",),
    )
    conn.commit()
    conn.close()
    again = store.start_signup(name="Фонд А", phone="+79990001122", email="owner@acme.org", ttl_seconds=3600, consent=True)
    assert again.email == "owner@acme.org"
    assert store.get_by_slug("ognivo").email.endswith("@spootnik.local")


@pytest.fixture()
def mailer() -> RecordingMailer:
    return RecordingMailer()


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mailer: RecordingMailer):
    monkeypatch.setattr(settings, "platform_db_path", str(tmp_path / "platform.db"))
    monkeypatch.setattr(settings, "data_root", str(tmp_path))
    monkeypatch.setattr(settings, "platform_base_domain", "spootnik.ru")
    platform_routes._signup_hits.clear()
    monkeypatch.setattr(platform_routes, "_SIGNUP_MAX_PER_HOUR", 10_000)
    monkeypatch.setattr(platform_routes, "ensure_sandbox_index", lambda **kwargs: True)
    deps.reset_platform_store()
    auth = AdminAuthService("admin", "secret")
    app.dependency_overrides[deps.get_admin_auth] = lambda: auth
    app.dependency_overrides[deps.get_mailer] = lambda: mailer
    _sandbox_tenant(deps.get_platform_store())
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()
        deps.reset_platform_store()


def _operator(client: TestClient) -> None:
    login = client.post("/v1/platform/login", json={"username": "admin", "password": "secret"})
    assert login.status_code == 200, login.text


def test_operator_sees_queue_and_sends_sandbox_email(client: TestClient, mailer: RecordingMailer) -> None:
    token = _signup(
        client, mailer, email="owner@acme.org", name="Фонд А", phone="8 (999) 000-11-22"
    )
    opened = client.get("/v1/platform/signup", params={"token": token})
    assert opened.status_code == 200, opened.text

    # Another application without a verified mailbox stays invisible.
    _signup(client, mailer, email="quiet@acme.org", name="Без почты", phone="+79990001133")

    _operator(client)
    listing = client.get("/v1/platform/onboarding")
    assert listing.status_code == 200, listing.text
    items = listing.json()["items"]
    assert [item["email"] for item in items] == ["owner@acme.org"]
    lead = items[0]
    assert lead["name"] == "Фонд А"
    assert lead["phone"] == "+7 999 000-11-22"
    assert lead["expired"] is False

    sent = client.post(f"/v1/platform/onboarding/{lead['id']}/sandbox")
    assert sent.status_code == 200, sent.text
    payload = sent.json()
    assert payload["status"] == "sent"
    assert payload["email"] == "owner@acme.org"
    assert payload["sandbox_slug"] == "ognivo"

    message = mailer.messages[-1]
    assert message["to"] == "owner@acme.org"
    assert "https://ognivo.spootnik.online/admin/" in message["text"]
    assert "https://ognivo.spootnik.online/" in message["text"]
    assert len(message["attachments"]) == 1
    attachment = message["attachments"][0]
    assert attachment.filename.endswith(".pdf")
    assert attachment.mimetype == "application/pdf"
    assert attachment.content.startswith(b"%PDF")
    pdf_text = _pdf_text(attachment.content)
    assert "Oracool" in pdf_text
    assert "ognivo.spootnik.online/admin" in pdf_text
    assert _password_from(message["text"]) in pdf_text

    sandbox = deps.get_platform_store().authenticate("owner@acme.org", _password_from(message["text"]))
    assert sandbox is not None and sandbox.slug == "ognivo"

    after = client.get("/v1/platform/onboarding").json()["items"]
    assert after[0]["sandbox_grants"] == 1
    assert after[0]["last_sandbox_at"]


def _password_from(text: str) -> str:
    match = re.search(r"пароль — ([a-z0-9-]{14})", text)
    assert match is not None
    return match.group(1)


def _pdf_text(content: bytes) -> str:
    import io

    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(content))
    return "\n".join(page.extract_text() or "" for page in reader.pages)


def test_sandbox_endpoint_requires_operator_and_valid_lead(client: TestClient) -> None:
    denied = client.post("/v1/platform/onboarding/1/sandbox")
    assert denied.status_code == 401

    _operator(client)
    missing = client.post("/v1/platform/onboarding/999/sandbox")
    assert missing.status_code == 404
