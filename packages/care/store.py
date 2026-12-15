"""SQLite storage for care profiles, presence, tasks and delivery log."""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import sqlite3
import threading
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from packages.care.models import (
    DEFAULT_INTRO,
    DEFAULT_WELCOME,
    CareConsent,
    CareContact,
    CareDelivery,
    CareMessage,
    CarePresence,
    CareProfile,
    CareSettings,
    CareTask,
    CareThread,
    ChannelAccount,
    TenantChannel,
    now_iso,
)

_TASK_STATUSES = {"pending", "running", "waiting_presence", "done", "skipped", "cancelled", "dead"}


class CareStore:
    def __init__(self, db_path: Path) -> None:
        self._path = Path(db_path)
        self._lock = threading.RLock()
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._init()

    def reset_tenant(self, tenant_id: int) -> None:
        """Drop all care data of one organization (sandbox reset)."""
        with self._lock, self._session() as conn:
            conn.execute("DELETE FROM care_messages WHERE tenant_id = ?", (tenant_id,))
            conn.execute("DELETE FROM care_tasks WHERE tenant_id = ?", (tenant_id,))
            conn.execute("DELETE FROM care_events WHERE tenant_id = ?", (tenant_id,))
            conn.execute("DELETE FROM care_threads WHERE tenant_id = ?", (tenant_id,))
            conn.execute("DELETE FROM care_profile_tokens WHERE tenant_id = ?", (tenant_id,))
            conn.execute("DELETE FROM care_link_tokens WHERE tenant_id = ?", (tenant_id,))
            conn.execute("DELETE FROM care_profiles WHERE tenant_id = ?", (tenant_id,))
            conn.execute("DELETE FROM care_presence WHERE tenant_id = ?", (tenant_id,))
            conn.execute("DELETE FROM care_settings WHERE tenant_id = ?", (tenant_id,))
            conn.execute("DELETE FROM tenant_channels WHERE tenant_id = ?", (tenant_id,))
            conn.execute("DELETE FROM channel_accounts WHERE tenant_id = ?", (tenant_id,))

    # -- settings ---------------------------------------------------------

    def has_settings(self, tenant_id: int) -> bool:
        with self._lock, self._session() as conn:
            row = conn.execute(
                "SELECT 1 FROM care_settings WHERE tenant_id = ?", (tenant_id,)
            ).fetchone()
        return row is not None

    def settings_for(self, tenant_id: int) -> CareSettings:
        with self._lock, self._session() as conn:
            row = conn.execute("SELECT * FROM care_settings WHERE tenant_id = ?", (tenant_id,)).fetchone()
        if row is None:
            shadow = os.getenv("CARE_SHADOW_MODE", "true").strip().lower() not in {"0", "false", "no"}
            return CareSettings(tenant_id=tenant_id, shadow_mode=shadow)
        return _settings(row)

    def update_settings(self, tenant_id: int, **fields: Any) -> CareSettings:
        current = self.settings_for(tenant_id)
        allowed = {
            "enabled",
            "nudge_enabled",
            "contact_ask_enabled",
            "outreach_enabled",
            "shadow_mode",
            "timezone",
            "quiet_start",
            "quiet_end",
            "nudge_delay_seconds",
            "contact_ask_delay_seconds",
            "max_nudges_per_session",
            "contact_ask_cooldown_days",
            "max_outreach_per_week",
            "intro_text",
            "welcome_text",
            "sms_enabled",
            "sms_sender",
            "sms_max_chars",
            "channel_priority",
        }
        patch = {key: value for key, value in fields.items() if key in allowed and value is not None}
        if not patch:
            return current
        values = {
            "enabled": int(current.enabled),
            "nudge_enabled": int(current.nudge_enabled),
            "contact_ask_enabled": int(current.contact_ask_enabled),
            "outreach_enabled": int(current.outreach_enabled),
            "shadow_mode": int(current.shadow_mode),
            "timezone": current.timezone,
            "quiet_start": current.quiet_start,
            "quiet_end": current.quiet_end,
            "nudge_delay_seconds": current.nudge_delay_seconds,
            "contact_ask_delay_seconds": current.contact_ask_delay_seconds,
            "max_nudges_per_session": current.max_nudges_per_session,
            "contact_ask_cooldown_days": current.contact_ask_cooldown_days,
            "max_outreach_per_week": current.max_outreach_per_week,
            "intro_text": current.intro_text or DEFAULT_INTRO,
            "welcome_text": current.welcome_text or DEFAULT_WELCOME,
            "sms_enabled": int(current.sms_enabled),
            "sms_sender": current.sms_sender,
            "sms_max_chars": current.sms_max_chars,
            "channel_priority": json.dumps(list(current.channel_priority), ensure_ascii=False),
        }
        for key, value in patch.items():
            if key == "channel_priority":
                values[key] = json.dumps(list(value), ensure_ascii=False)
            elif key in {"enabled", "nudge_enabled", "contact_ask_enabled", "outreach_enabled", "shadow_mode", "sms_enabled"}:
                values[key] = int(bool(value))
            else:
                values[key] = value
        now = now_iso()
        with self._lock, self._session() as conn:
            conn.execute(
                """
                INSERT INTO care_settings (
                    tenant_id, enabled, nudge_enabled, contact_ask_enabled, outreach_enabled,
                    shadow_mode, timezone, quiet_start, quiet_end, nudge_delay_seconds,
                    contact_ask_delay_seconds, max_nudges_per_session, contact_ask_cooldown_days,
                    max_outreach_per_week, intro_text, welcome_text, sms_enabled, sms_sender, sms_max_chars,
                    channel_priority_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(tenant_id) DO UPDATE SET
                    enabled = excluded.enabled,
                    nudge_enabled = excluded.nudge_enabled,
                    contact_ask_enabled = excluded.contact_ask_enabled,
                    outreach_enabled = excluded.outreach_enabled,
                    shadow_mode = excluded.shadow_mode,
                    timezone = excluded.timezone,
                    quiet_start = excluded.quiet_start,
                    quiet_end = excluded.quiet_end,
                    nudge_delay_seconds = excluded.nudge_delay_seconds,
                    contact_ask_delay_seconds = excluded.contact_ask_delay_seconds,
                    max_nudges_per_session = excluded.max_nudges_per_session,
                    contact_ask_cooldown_days = excluded.contact_ask_cooldown_days,
                    max_outreach_per_week = excluded.max_outreach_per_week,
                    intro_text = excluded.intro_text,
                    welcome_text = excluded.welcome_text,
                    sms_enabled = excluded.sms_enabled,
                    sms_sender = excluded.sms_sender,
                    sms_max_chars = excluded.sms_max_chars,
                    channel_priority_json = excluded.channel_priority_json,
                    updated_at = excluded.updated_at
                """,
                (
                    tenant_id,
                    values["enabled"],
                    values["nudge_enabled"],
                    values["contact_ask_enabled"],
                    values["outreach_enabled"],
                    values["shadow_mode"],
                    values["timezone"],
                    values["quiet_start"],
                    values["quiet_end"],
                    values["nudge_delay_seconds"],
                    values["contact_ask_delay_seconds"],
                    values["max_nudges_per_session"],
                    values["contact_ask_cooldown_days"],
                    values["max_outreach_per_week"],
                    values["intro_text"],
                    values["welcome_text"],
                    values["sms_enabled"],
                    values["sms_sender"],
                    values["sms_max_chars"],
                    values["channel_priority"],
                    now,
                ),
            )
        return self.settings_for(tenant_id)

    # -- channel registry -------------------------------------------------

    def create_account(
        self,
        *,
        key: str,
        provider: str,
        tenant_id: int,
        owner: str = "platform",
        status: str = "draft",
        mode: str = "mock",
        display_name: str = "",
        credentials_ref: str = "",
        config: dict[str, Any] | None = None,
    ) -> ChannelAccount:
        now = now_iso()
        payload = json.dumps(config or {}, ensure_ascii=False)
        with self._lock, self._session() as conn:
            conn.execute(
                """
                INSERT INTO channel_accounts (
                    key, provider, tenant_id, owner, status, mode,
                    display_name, credentials_ref, config_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    provider = excluded.provider,
                    tenant_id = excluded.tenant_id,
                    owner = excluded.owner,
                    status = excluded.status,
                    mode = excluded.mode,
                    display_name = excluded.display_name,
                    credentials_ref = excluded.credentials_ref,
                    config_json = excluded.config_json,
                    updated_at = excluded.updated_at
                """,
                (
                    key.strip(),
                    provider.strip().lower(),
                    tenant_id,
                    owner,
                    status,
                    mode,
                    display_name,
                    credentials_ref,
                    payload,
                    now,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM channel_accounts WHERE key = ?", (key.strip(),)).fetchone()
        return _account(row)

    def get_account(self, account_id: int) -> ChannelAccount | None:
        with self._lock, self._session() as conn:
            row = conn.execute("SELECT * FROM channel_accounts WHERE id = ?", (account_id,)).fetchone()
        return _account(row) if row is not None else None

    def get_account_by_key(self, key: str) -> ChannelAccount | None:
        with self._lock, self._session() as conn:
            row = conn.execute("SELECT * FROM channel_accounts WHERE key = ?", (key.strip(),)).fetchone()
        return _account(row) if row is not None else None

    def list_accounts(
        self,
        *,
        tenant_id: int | None = None,
        provider: str | None = None,
        active_only: bool = False,
    ) -> list[ChannelAccount]:
        clauses: list[str] = []
        params: list[Any] = []
        if tenant_id is not None:
            clauses.append("tenant_id = ?")
            params.append(tenant_id)
        if provider:
            clauses.append("provider = ?")
            params.append(provider.strip().lower())
        if active_only:
            clauses.append("status = 'active'")
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._lock, self._session() as conn:
            rows = conn.execute(
                f"SELECT * FROM channel_accounts{where} ORDER BY id", tuple(params)
            ).fetchall()
        return [_account(row) for row in rows]

    def update_account(self, account_id: int, **fields: Any) -> ChannelAccount:
        current = self.get_account(account_id)
        if current is None:
            raise KeyError(f"channel account {account_id} not found")
        allowed = {"owner", "status", "mode", "display_name", "credentials_ref", "config", "tenant_id", "provider"}
        patch = {key: value for key, value in fields.items() if key in allowed and value is not None}
        if not patch:
            return current
        config = current.config
        if "config" in patch:
            config = patch.pop("config")
        now = now_iso()
        with self._lock, self._session() as conn:
            conn.execute(
                """
                UPDATE channel_accounts SET
                    tenant_id = ?, provider = ?, owner = ?, status = ?, mode = ?,
                    display_name = ?, credentials_ref = ?, config_json = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    patch.get("tenant_id", current.tenant_id),
                    patch.get("provider", current.provider),
                    patch.get("owner", current.owner),
                    patch.get("status", current.status),
                    patch.get("mode", current.mode),
                    patch.get("display_name", current.display_name),
                    patch.get("credentials_ref", current.credentials_ref),
                    json.dumps(config, ensure_ascii=False),
                    now,
                    account_id,
                ),
            )
            row = conn.execute("SELECT * FROM channel_accounts WHERE id = ?", (account_id,)).fetchone()
        return _account(row)

    def delete_account(self, account_id: int) -> None:
        with self._lock, self._session() as conn:
            conn.execute("DELETE FROM channel_accounts WHERE id = ?", (account_id,))

    def create_tenant_channel(
        self,
        *,
        tenant_id: int,
        account_id: int,
        channel: str,
        address: str = "",
        enabled: bool = False,
        presentation: dict[str, Any] | None = None,
    ) -> TenantChannel:
        now = now_iso()
        payload = json.dumps(presentation or {}, ensure_ascii=False)
        with self._lock, self._session() as conn:
            conn.execute(
                """
                INSERT INTO tenant_channels (
                    tenant_id, account_id, channel, address, enabled,
                    presentation_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(account_id) DO UPDATE SET
                    tenant_id = excluded.tenant_id,
                    channel = excluded.channel,
                    address = excluded.address,
                    enabled = excluded.enabled,
                    presentation_json = excluded.presentation_json,
                    updated_at = excluded.updated_at
                """,
                (
                    tenant_id,
                    account_id,
                    _clean_channel(channel),
                    address,
                    int(bool(enabled)),
                    payload,
                    now,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM tenant_channels WHERE account_id = ?", (account_id,)).fetchone()
        return _tenant_channel(row)

    def get_tenant_channel(self, account_id: int) -> TenantChannel | None:
        with self._lock, self._session() as conn:
            row = conn.execute(
                "SELECT * FROM tenant_channels WHERE account_id = ?", (account_id,)
            ).fetchone()
        return _tenant_channel(row) if row is not None else None

    def list_tenant_channels(self, tenant_id: int) -> list[TenantChannel]:
        with self._lock, self._session() as conn:
            rows = conn.execute(
                "SELECT * FROM tenant_channels WHERE tenant_id = ? ORDER BY id", (tenant_id,)
            ).fetchall()
        return [_tenant_channel(row) for row in rows]

    def update_tenant_channel(self, channel_id: int, **fields: Any) -> TenantChannel:
        with self._lock, self._session() as conn:
            row = conn.execute("SELECT * FROM tenant_channels WHERE id = ?", (channel_id,)).fetchone()
            if row is None:
                raise KeyError(f"tenant channel {channel_id} not found")
            current = _tenant_channel(row)
            allowed = {"address", "enabled", "presentation", "channel", "tenant_id"}
            patch = {key: value for key, value in fields.items() if key in allowed and value is not None}
            presentation = current.presentation
            if "presentation" in patch:
                presentation = patch.pop("presentation")
            conn.execute(
                """
                UPDATE tenant_channels SET
                    tenant_id = ?, channel = ?, address = ?, enabled = ?,
                    presentation_json = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    patch.get("tenant_id", current.tenant_id),
                    patch.get("channel", current.channel),
                    patch.get("address", current.address),
                    int(bool(patch.get("enabled", current.enabled))),
                    json.dumps(presentation, ensure_ascii=False),
                    now_iso(),
                    channel_id,
                ),
            )
            row = conn.execute("SELECT * FROM tenant_channels WHERE id = ?", (channel_id,)).fetchone()
        return _tenant_channel(row)

    def account_for_tenant(self, tenant_id: int, provider: str) -> ChannelAccount | None:
        """The active dedicated account of a tenant with an enabled channel."""
        accounts = self.list_accounts(tenant_id=tenant_id, provider=provider, active_only=True)
        for account in accounts:
            channel = self.get_tenant_channel(account.id)
            if channel is not None and channel.enabled:
                return account
        return None

    def assign_unbound_records(self, tenant_id: int, channel: str, account_id: int) -> dict[str, int]:
        """Backfill legacy rows that predate the channel account registry."""
        channel = _clean_channel(channel)
        with self._lock, self._session() as conn:
            counts = {}
            for table in ("care_threads", "care_messages", "care_link_tokens"):
                cursor = conn.execute(
                    f"UPDATE {table} SET account_id = ? WHERE tenant_id = ? AND channel = ? AND account_id = 0",
                    (account_id, tenant_id, channel),
                )
                counts[table] = cursor.rowcount
        return counts

    def get_mail_state(self, account_id: int) -> tuple[str, int]:
        with self._lock, self._session() as conn:
            row = conn.execute(
                "SELECT uidvalidity, last_uid FROM mail_sync_state WHERE account_id = ?",
                (account_id,),
            ).fetchone()
        if row is None:
            return "", 0
        return str(row["uidvalidity"] or ""), int(row["last_uid"] or 0)

    def set_mail_state(self, account_id: int, *, uidvalidity: str, last_uid: int) -> None:
        with self._lock, self._session() as conn:
            conn.execute(
                """
                INSERT INTO mail_sync_state (account_id, uidvalidity, last_uid, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(account_id) DO UPDATE SET
                    uidvalidity = excluded.uidvalidity,
                    last_uid = excluded.last_uid,
                    updated_at = excluded.updated_at
                """,
                (account_id, uidvalidity, last_uid, now_iso()),
            )

    def profile_for_contact(self, tenant_id: int, channel: str, normalized: str):
        with self._lock, self._session() as conn:
            row = conn.execute(
                """
                SELECT p.* FROM care_profiles p
                JOIN care_contacts c ON c.profile_id = p.id
                WHERE c.tenant_id = ? AND c.channel = ? AND c.normalized = ?
                LIMIT 1
                """,
                (tenant_id, _contact_channel(channel), normalized),
            ).fetchone()
        return _profile(row) if row is not None else None

    # -- profiles and contacts -------------------------------------------

    def create_profile(
        self,
        tenant_id: int,
        *,
        name: str = "",
        role: str = "unknown",
        preferred_channel: str = "",
    ) -> CareProfile:
        now = now_iso()
        with self._lock, self._session() as conn:
            cursor = conn.execute(
                """
                INSERT INTO care_profiles (
                    tenant_id, status, name, role, preferred_channel, card_json,
                    card_version, last_activity_at, created_at, updated_at
                ) VALUES (?, 'active', ?, ?, ?, '{}', 0, ?, ?, ?)
                """,
                (tenant_id, name[:200], role, preferred_channel, now, now, now),
            )
            profile_id = int(cursor.lastrowid or 0)
        profile = self.get_profile(profile_id, tenant_id=tenant_id)
        if profile is None:
            raise RuntimeError("care profile was not created")
        return profile

    def ensure_profile_name(self, profile_id: int, *, tenant_id: int, name: str) -> CareProfile | None:
        """Fill a name only when the card does not have one yet.

        A name entered by an operator or extracted from a contact request must
        win over the messenger display name.
        """
        clean = " ".join((name or "").split())[:200]
        if clean:
            with self._lock, self._session() as conn:
                conn.execute(
                    """
                    UPDATE care_profiles
                    SET name = ?, updated_at = ?
                    WHERE id = ? AND tenant_id = ? AND TRIM(name) = ''
                    """,
                    (clean, now_iso(), profile_id, tenant_id),
                )
        return self.get_profile(profile_id, tenant_id=tenant_id)

    def get_profile(self, profile_id: int, *, tenant_id: int) -> CareProfile | None:
        with self._lock, self._session() as conn:
            row = conn.execute(
                "SELECT * FROM care_profiles WHERE id = ? AND tenant_id = ?",
                (profile_id, tenant_id),
            ).fetchone()
        return _profile(row) if row is not None else None

    def list_profiles(self, *, tenant_id: int, limit: int = 50, offset: int = 0) -> list[CareProfile]:
        limit = max(1, min(int(limit), 200))
        offset = max(0, int(offset))
        with self._lock, self._session() as conn:
            rows = conn.execute(
                """
                SELECT * FROM care_profiles
                WHERE tenant_id = ?
                ORDER BY last_activity_at DESC, updated_at DESC, id DESC
                LIMIT ? OFFSET ?
                """,
                (tenant_id, limit, offset),
            ).fetchall()
        return [profile for row in rows if (profile := _profile(row)) is not None]

    def count_profiles(self, *, tenant_id: int) -> int:
        with self._lock, self._session() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS total FROM care_profiles WHERE tenant_id = ?",
                (tenant_id,),
            ).fetchone()
        return int(row["total"] if row is not None else 0)

    def consents_for_profile(
        self,
        profile_id: int,
        *,
        tenant_id: int,
        limit: int = 50,
    ) -> list[CareConsent]:
        limit = max(1, min(int(limit), 200))
        with self._lock, self._session() as conn:
            rows = conn.execute(
                """
                SELECT * FROM care_consents
                WHERE profile_id = ? AND tenant_id = ?
                ORDER BY id DESC LIMIT ?
                """,
                (profile_id, tenant_id, limit),
            ).fetchall()
        return [_consent(row) for row in rows]

    def profile_for_session(self, session_id: str, *, tenant_id: int) -> CareProfile | None:
        with self._lock, self._session() as conn:
            row = conn.execute(
                """
                SELECT p.* FROM care_profiles p
                JOIN care_profile_sessions ps ON ps.profile_id = p.id
                WHERE ps.session_id = ? AND p.tenant_id = ?
                LIMIT 1
                """,
                (session_id, tenant_id),
            ).fetchone()
        return _profile(row) if row is not None else None

    def sessions_for_profile(
        self,
        profile_id: int,
        *,
        tenant_id: int,
        limit: int = 50,
    ) -> list[dict[str, str]]:
        limit = max(1, min(int(limit), 200))
        with self._lock, self._session() as conn:
            rows = conn.execute(
                """
                SELECT session_id, linked_at, linked_by
                FROM care_profile_sessions
                WHERE profile_id = ? AND tenant_id = ?
                ORDER BY linked_at DESC, session_id DESC
                LIMIT ?
                """,
                (profile_id, tenant_id, limit),
            ).fetchall()
        return [
            {
                "session_id": str(row["session_id"]),
                "linked_at": str(row["linked_at"]),
                "linked_by": str(row["linked_by"]),
            }
            for row in rows
        ]

    def link_session(
        self,
        profile_id: int,
        session_id: str,
        *,
        tenant_id: int,
        linked_by: str = "session",
    ) -> None:
        now = now_iso()
        with self._lock, self._session() as conn:
            conn.execute(
                """
                INSERT INTO care_profile_sessions (profile_id, session_id, tenant_id, linked_at, linked_by)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(profile_id, session_id) DO UPDATE SET
                    tenant_id = excluded.tenant_id,
                    linked_at = excluded.linked_at,
                    linked_by = excluded.linked_by
                """,
                (profile_id, session_id, tenant_id, now, linked_by),
            )

    def save_card(
        self,
        profile_id: int,
        *,
        tenant_id: int,
        card: dict[str, Any],
        facts: list[dict[str, Any]],
        source: str = "llm",
        source_message_id: int = 0,
    ) -> int:
        payload = json.dumps(card, ensure_ascii=False)
        now = now_iso()
        with self._lock, self._session() as conn:
            row = conn.execute(
                "SELECT card_version FROM care_profiles WHERE id = ? AND tenant_id = ?",
                (profile_id, tenant_id),
            ).fetchone()
            if row is None:
                raise KeyError("care profile not found")
            version = int(row["card_version"]) + 1
            conn.execute(
                """
                UPDATE care_profiles
                SET card_json = ?, card_version = ?, card_updated_at = ?,
                    card_source_message_id = ?, updated_at = ?
                WHERE id = ? AND tenant_id = ?
                """,
                (payload, version, now, max(0, source_message_id), now, profile_id, tenant_id),
            )
            conn.execute(
                """
                INSERT INTO care_profile_revisions (
                    tenant_id, profile_id, version, card_json, source, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (tenant_id, profile_id, version, payload, source, now),
            )
            for fact in facts[:40]:
                key = str(fact.get("key") or "").strip()[:120]
                value = str(fact.get("value") or "").strip()[:200]
                if not key or not value:
                    continue
                cursor = conn.execute(
                    """
                    INSERT INTO care_profile_facts (
                        tenant_id, profile_id, key, value, confidence, source_session_id,
                        source_message_id, quote, observed_at, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        tenant_id,
                        profile_id,
                        key,
                        value,
                        float(fact.get("confidence") or 0.5),
                        str(fact.get("source_session_id") or "")[:64],
                        int(fact.get("source_message_id") or 0) or None,
                        str(fact.get("quote") or "")[:300],
                        str(fact.get("observed_at") or now),
                        now,
                    ),
                )
                new_id = int(cursor.lastrowid or 0)
                conn.execute(
                    "UPDATE care_profile_facts SET superseded_by = ? WHERE profile_id = ? AND key = ? AND id != ? AND superseded_by IS NULL",
                    (new_id, profile_id, key, new_id),
                )
        return version

    def profile_facts(self, profile_id: int, *, tenant_id: int) -> list[dict[str, Any]]:
        with self._lock, self._session() as conn:
            rows = conn.execute(
                """
                SELECT * FROM care_profile_facts
                WHERE profile_id = ? AND tenant_id = ? AND superseded_by IS NULL
                ORDER BY observed_at DESC, id DESC
                """,
                (profile_id, tenant_id),
            ).fetchall()
        return [dict(row) for row in rows]

    def touch_profile(self, profile_id: int, *, tenant_id: int) -> None:
        now = now_iso()
        with self._lock, self._session() as conn:
            conn.execute(
                "UPDATE care_profiles SET last_activity_at = ?, updated_at = ? WHERE id = ? AND tenant_id = ?",
                (now, now, profile_id, tenant_id),
            )

    def pause_profile(self, profile_id: int, *, tenant_id: int, days: int = 30) -> None:
        until = (datetime.now(UTC) + timedelta(days=max(1, days))).isoformat()
        with self._lock, self._session() as conn:
            conn.execute(
                "UPDATE care_profiles SET paused_until = ?, updated_at = ? WHERE id = ? AND tenant_id = ?",
                (until, now_iso(), profile_id, tenant_id),
            )

    def upsert_contact(
        self,
        profile_id: int,
        *,
        tenant_id: int,
        channel: str,
        value: str,
        normalized: str,
        source: str = "widget",
        status: str = "unverified",
        external_id: str = "",
        external_chat_id: str = "",
    ) -> CareContact:
        channel = _contact_channel(channel)
        normalized = normalized.strip().lower()
        now = now_iso()
        with self._lock, self._session() as conn:
            existing = conn.execute(
                "SELECT * FROM care_contacts WHERE tenant_id = ? AND channel = ? AND normalized = ?",
                (tenant_id, channel, normalized),
            ).fetchone()
            if existing is not None:
                if int(existing["profile_id"]) != profile_id:
                    return _contact(existing)
                next_status = _max_status(existing["status"], status)
                conn.execute(
                    """
                    UPDATE care_contacts
                    SET value = ?, source = ?, status = ?, external_id = ?,
                        external_chat_id = ?, verified_at = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        value[:300],
                        source,
                        next_status,
                        external_id or existing["external_id"],
                        external_chat_id or existing["external_chat_id"],
                        now if next_status == "bound" else existing["verified_at"],
                        now,
                        existing["id"],
                    ),
                )
                row = conn.execute("SELECT * FROM care_contacts WHERE id = ?", (existing["id"],)).fetchone()
                return _contact(row)
            cursor = conn.execute(
                """
                INSERT INTO care_contacts (
                    profile_id, tenant_id, channel, value, normalized, external_id,
                    external_chat_id, status, source, verified_at, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    profile_id,
                    tenant_id,
                    channel,
                    value[:300],
                    normalized,
                    external_id,
                    external_chat_id,
                    status,
                    source,
                    now if status == "bound" else "",
                    now,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM care_contacts WHERE id = ?", (cursor.lastrowid,)).fetchone()
        return _contact(row)

    def has_contact(self, profile_id: int, *, tenant_id: int, channel: str | None = None) -> bool:
        with self._lock, self._session() as conn:
            if channel:
                row = conn.execute(
                    "SELECT 1 FROM care_contacts WHERE profile_id = ? AND tenant_id = ? AND channel = ? AND status != 'blocked' LIMIT 1",
                    (profile_id, tenant_id, _contact_channel(channel)),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT 1 FROM care_contacts WHERE profile_id = ? AND tenant_id = ? AND status != 'blocked' LIMIT 1",
                    (profile_id, tenant_id),
                ).fetchone()
        return row is not None

    def bind_contact(
        self,
        profile_id: int,
        *,
        tenant_id: int,
        channel: str,
        external_id: str,
        external_chat_id: str = "",
        value: str = "",
        normalized: str = "",
    ) -> CareContact:
        channel = _contact_channel(channel)
        now = now_iso()
        display = (value or external_id).strip()[:300]
        norm = (normalized or display).strip()[:300]
        with self._lock, self._session() as conn:
            row = conn.execute(
                "SELECT * FROM care_contacts WHERE profile_id = ? AND tenant_id = ? AND channel = ? ORDER BY id LIMIT 1",
                (profile_id, tenant_id, channel),
            ).fetchone()
            if row is None:
                cursor = conn.execute(
                    """
                    INSERT INTO care_contacts (
                        profile_id, tenant_id, channel, value, normalized, external_id,
                        external_chat_id, status, source, verified_at, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 'bound', 'messenger', ?, ?, ?)
                    """,
                    (
                        profile_id,
                        tenant_id,
                        channel,
                        display,
                        norm.lower(),
                        external_id,
                        external_chat_id,
                        now,
                        now,
                        now,
                    ),
                )
                row = conn.execute("SELECT * FROM care_contacts WHERE id = ?", (cursor.lastrowid,)).fetchone()
            else:
                conn.execute(
                    """
                    UPDATE care_contacts
                    SET value = ?, normalized = ?, external_id = ?, external_chat_id = ?,
                        status = 'bound', verified_at = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (display, norm.lower(), external_id, external_chat_id, now, now, row["id"]),
                )
                row = conn.execute("SELECT * FROM care_contacts WHERE id = ?", (row["id"],)).fetchone()
        return _contact(row)

    def contact_for_profile(self, profile_id: int, *, tenant_id: int) -> list[CareContact]:
        with self._lock, self._session() as conn:
            rows = conn.execute(
                "SELECT * FROM care_contacts WHERE profile_id = ? AND tenant_id = ? ORDER BY id",
                (profile_id, tenant_id),
            ).fetchall()
        return [_contact(row) for row in rows]

    def contact_asked_recently(self, profile_id: int, *, tenant_id: int, days: int) -> bool:
        if days <= 0:
            return False
        cutoff = (datetime.now(UTC) - timedelta(days=days)).isoformat()
        with self._lock, self._session() as conn:
            row = conn.execute(
                "SELECT contact_asked_at FROM care_profiles WHERE id = ? AND tenant_id = ?",
                (profile_id, tenant_id),
            ).fetchone()
        return bool(row and row["contact_asked_at"] and row["contact_asked_at"] > cutoff)

    def mark_contact_asked(self, profile_id: int, *, tenant_id: int) -> None:
        now = now_iso()
        with self._lock, self._session() as conn:
            conn.execute(
                "UPDATE care_profiles SET contact_asked_at = ?, updated_at = ? WHERE id = ? AND tenant_id = ?",
                (now, now, profile_id, tenant_id),
            )

    # -- consents ---------------------------------------------------------

    def add_consent(
        self,
        profile_id: int,
        *,
        tenant_id: int,
        scope: str,
        channel: str = "",
        granted: bool,
        text_version: str,
        source: str,
    ) -> CareConsent:
        now = now_iso()
        with self._lock, self._session() as conn:
            cursor = conn.execute(
                """
                INSERT INTO care_consents (
                    tenant_id, profile_id, scope, channel, granted, text_version, source,
                    created_at, revoked_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    tenant_id,
                    profile_id,
                    scope,
                    _clean_channel(channel) if channel else "",
                    int(bool(granted)),
                    text_version,
                    source,
                    now,
                    "" if granted else now,
                ),
            )
            row = conn.execute("SELECT * FROM care_consents WHERE id = ?", (cursor.lastrowid,)).fetchone()
        return _consent(row)

    def has_consent(self, profile_id: int, *, tenant_id: int, scope: str, channel: str = "") -> bool:
        with self._lock, self._session() as conn:
            if channel:
                row = conn.execute(
                    """
                    SELECT granted, revoked_at FROM care_consents
                    WHERE profile_id = ? AND tenant_id = ? AND scope = ?
                      AND (channel = ? OR channel = '')
                    ORDER BY id DESC LIMIT 1
                    """,
                    (profile_id, tenant_id, scope, _clean_channel(channel)),
                ).fetchone()
            else:
                row = conn.execute(
                    """
                    SELECT granted, revoked_at FROM care_consents
                    WHERE profile_id = ? AND tenant_id = ? AND scope = ?
                    ORDER BY id DESC LIMIT 1
                    """,
                    (profile_id, tenant_id, scope),
                ).fetchone()
        return bool(row and row["granted"] and not row["revoked_at"])

    # -- presence ---------------------------------------------------------

    def upsert_presence(
        self,
        session_id: str,
        *,
        tenant_id: int | None,
        widget_open: bool,
        visible: bool,
        typing: bool = False,
    ) -> CarePresence:
        now = now_iso()
        with self._lock, self._session() as conn:
            conn.execute(
                """
                INSERT INTO care_presence (
                    session_id, tenant_id, widget_open, visible, last_seen_at, last_typing_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(session_id) DO UPDATE SET
                    tenant_id = excluded.tenant_id,
                    widget_open = excluded.widget_open,
                    visible = excluded.visible,
                    last_seen_at = excluded.last_seen_at,
                    last_typing_at = CASE
                        WHEN excluded.last_typing_at != '' THEN excluded.last_typing_at
                        ELSE care_presence.last_typing_at
                    END
                """,
                (session_id, tenant_id, int(widget_open), int(visible), now, now if typing else ""),
            )
            row = conn.execute("SELECT * FROM care_presence WHERE session_id = ?", (session_id,)).fetchone()
        return _presence(row)

    def presence_for(self, session_id: str) -> CarePresence | None:
        with self._lock, self._session() as conn:
            row = conn.execute("SELECT * FROM care_presence WHERE session_id = ?", (session_id,)).fetchone()
        return _presence(row) if row is not None else None

    def is_present(self, session_id: str, *, ttl_seconds: int = 60) -> bool:
        row = self.presence_for(session_id)
        if row is None or not row.widget_open or not row.visible:
            return False
        try:
            last = datetime.fromisoformat(row.last_seen_at)
        except ValueError:
            return False
        if last.tzinfo is None:
            last = last.replace(tzinfo=UTC)
        return (datetime.now(UTC) - last).total_seconds() <= ttl_seconds

    # -- tasks ------------------------------------------------------------

    def enqueue_task(
        self,
        *,
        tenant_id: int,
        kind: str,
        due_at: str,
        dedupe_key: str,
        session_id: str = "",
        profile_id: int | None = None,
        payload: dict[str, Any] | None = None,
        max_attempts: int = 3,
    ) -> CareTask | None:
        now = now_iso()
        with self._lock, self._session() as conn:
            cursor = conn.execute(
                """
                INSERT OR IGNORE INTO care_tasks (
                    tenant_id, profile_id, session_id, kind, due_at, status, attempts,
                    max_attempts, dedupe_key, payload_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, 'pending', 0, ?, ?, ?, ?, ?)
                """,
                (
                    tenant_id,
                    profile_id,
                    session_id,
                    kind,
                    due_at,
                    max(1, max_attempts),
                    dedupe_key,
                    json.dumps(payload or {}, ensure_ascii=False),
                    now,
                    now,
                ),
            )
            if not cursor.rowcount:
                return None
            row = conn.execute("SELECT * FROM care_tasks WHERE id = ?", (cursor.lastrowid,)).fetchone()
        return _task(row)

    def claim_due_tasks(
        self,
        *,
        limit: int = 20,
        lease_seconds: int = 120,
        now: datetime | None = None,
    ) -> list[CareTask]:
        now = now or datetime.now(UTC)
        now_text = now.isoformat()
        lease_text = (now + timedelta(seconds=max(30, lease_seconds))).isoformat()
        with self._lock, self._session() as conn:
            conn.execute("BEGIN IMMEDIATE")
            rows = conn.execute(
                """
                SELECT id FROM care_tasks
                WHERE status = 'pending' AND due_at <= ?
                ORDER BY due_at, id
                LIMIT ?
                """,
                (now_text, max(1, limit)),
            ).fetchall()
            ids = [int(row["id"]) for row in rows]
            for task_id in ids:
                conn.execute(
                    """
                    UPDATE care_tasks
                    SET status = 'running', lease_until = ?, attempts = attempts + 1,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (lease_text, now_text, task_id),
                )
            claimed = [
                _task(row)
                for row in conn.execute(
                    "SELECT * FROM care_tasks WHERE id IN (%s)" % ",".join("?" for _ in ids),
                    ids,
                ).fetchall()
            ] if ids else []
        return claimed

    def recover_leases(self) -> int:
        now = now_iso()
        with self._lock, self._session() as conn:
            cursor = conn.execute(
                """
                UPDATE care_tasks
                SET status = 'pending', lease_until = '', updated_at = ?
                WHERE status = 'running' AND lease_until != '' AND lease_until <= ?
                """,
                (now, now),
            )
        return int(cursor.rowcount or 0)

    def finish_task(self, task_id: int, *, status: str = "done", error: str = "") -> None:
        if status not in _TASK_STATUSES:
            status = "done"
        with self._lock, self._session() as conn:
            conn.execute(
                """
                UPDATE care_tasks
                SET status = ?, last_error = ?, lease_until = '', updated_at = ?
                WHERE id = ?
                """,
                (status, error[:500], now_iso(), task_id),
            )

    def retry_task(self, task_id: int, *, due_at: str, error: str = "") -> None:
        with self._lock, self._session() as conn:
            conn.execute(
                """
                UPDATE care_tasks
                SET status = 'pending', due_at = ?, last_error = ?, lease_until = '',
                    updated_at = ?
                WHERE id = ?
                """,
                (due_at, error[:500], now_iso(), task_id),
            )

    def wait_for_presence(self, task_id: int) -> None:
        with self._lock, self._session() as conn:
            conn.execute(
                "UPDATE care_tasks SET status = 'waiting_presence', lease_until = '', updated_at = ? WHERE id = ?",
                (now_iso(), task_id),
            )

    def wake_presence(self, session_id: str) -> int:
        now = now_iso()
        with self._lock, self._session() as conn:
            cursor = conn.execute(
                """
                UPDATE care_tasks
                SET status = 'pending', due_at = ?, updated_at = ?
                WHERE session_id = ? AND status = 'waiting_presence'
                """,
                (now, now, session_id),
            )
        return int(cursor.rowcount or 0)

    def task_by_id(self, task_id: int) -> CareTask | None:
        with self._lock, self._session() as conn:
            row = conn.execute("SELECT * FROM care_tasks WHERE id = ?", (task_id,)).fetchone()
        return _task(row) if row is not None else None

    # -- delivery log -----------------------------------------------------

    def record_message(
        self,
        *,
        tenant_id: int,
        session_id: str,
        channel: str,
        direction: str,
        text: str,
        kind: str = "dialog",
        status: str = "stored",
        profile_id: int | None = None,
        thread_id: int | None = None,
        dialogue_message_id: int | None = None,
        external_message_id: str = "",
        error: str = "",
        account_id: int = 0,
    ) -> CareMessage:
        now = now_iso()
        with self._lock, self._session() as conn:
            cursor = conn.execute(
                """
                INSERT INTO care_messages (
                    tenant_id, profile_id, thread_id, account_id, session_id, channel, direction,
                    dialogue_message_id, external_message_id, kind, status, text, error, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    tenant_id,
                    profile_id,
                    thread_id,
                    account_id or 0,
                    session_id,
                    _clean_channel(channel),
                    direction,
                    dialogue_message_id,
                    external_message_id[:200],
                    kind,
                    status,
                    text[:4000],
                    error[:500],
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM care_messages WHERE id = ?", (cursor.lastrowid,)).fetchone()
        return _message(row)

    def count_messages(self, session_id: str, *, kind: str, since: str = "") -> int:
        with self._lock, self._session() as conn:
            if since:
                row = conn.execute(
                    "SELECT COUNT(*) AS total FROM care_messages WHERE session_id = ? AND kind = ? AND created_at >= ?",
                    (session_id, kind, since),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT COUNT(*) AS total FROM care_messages WHERE session_id = ? AND kind = ?",
                    (session_id, kind),
                ).fetchone()
        return int(row["total"] if row is not None else 0)

    def update_message_status(self, message_id: int, *, status: str, external_message_id: str = "", error: str = "") -> None:
        with self._lock, self._session() as conn:
            conn.execute(
                """
                UPDATE care_messages
                SET status = ?, external_message_id = COALESCE(NULLIF(?, ''), external_message_id),
                    error = ?
                WHERE id = ?
                """,
                (status, external_message_id[:200], error[:500], message_id),
            )

    def delivery_for_session(self, session_id: str, *, tenant_id: int) -> dict[int, CareDelivery]:
        with self._lock, self._session() as conn:
            rows = conn.execute(
                """
                SELECT * FROM care_messages
                WHERE session_id = ? AND tenant_id = ?
                ORDER BY id
                """,
                (session_id, tenant_id),
            ).fetchall()
        result: dict[int, CareDelivery] = {}
        for row in rows:
            if row["dialogue_message_id"]:
                result[int(row["dialogue_message_id"])] = _delivery(row)
        return result

    def delivery_summary(self, session_ids: list[str], *, tenant_id: int) -> dict[str, dict[str, Any]]:
        if not session_ids:
            return {}
        placeholders = ",".join("?" for _ in session_ids)
        with self._lock, self._session() as conn:
            rows = conn.execute(
                f"""
                SELECT session_id, status, kind, error, created_at
                FROM care_messages
                WHERE tenant_id = ? AND session_id IN ({placeholders})
                ORDER BY id
                """,
                (tenant_id, *session_ids),
            ).fetchall()
        summary: dict[str, dict[str, Any]] = {}
        for row in rows:
            item = summary.setdefault(
                row["session_id"],
                {"last_status": "", "failed_count": 0, "last_kind": ""},
            )
            item["last_status"] = row["status"]
            item["last_kind"] = row["kind"]
            if row["status"] == "failed":
                item["failed_count"] += 1
        return summary

    # -- threads ----------------------------------------------------------

    def upsert_thread(
        self,
        *,
        tenant_id: int,
        profile_id: int,
        channel: str,
        external_id: str,
        external_chat_id: str,
        dialogue_session_id: str,
        status: str = "active",
        account_id: int = 0,
    ) -> CareThread:
        now = now_iso()
        with self._lock, self._session() as conn:
            conn.execute(
                """
                INSERT INTO care_threads (
                    tenant_id, profile_id, account_id, channel, external_id, external_chat_id,
                    dialogue_session_id, status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(tenant_id, channel, external_id) DO UPDATE SET
                    profile_id = excluded.profile_id,
                    account_id = excluded.account_id,
                    external_chat_id = excluded.external_chat_id,
                    dialogue_session_id = excluded.dialogue_session_id,
                    status = excluded.status,
                    updated_at = excluded.updated_at
                """,
                (
                    tenant_id,
                    profile_id,
                    account_id or 0,
                    _clean_channel(channel),
                    external_id,
                    external_chat_id,
                    dialogue_session_id,
                    status,
                    now,
                    now,
                ),
            )
            row = conn.execute(
                "SELECT * FROM care_threads WHERE tenant_id = ? AND channel = ? AND external_id = ?",
                (tenant_id, _clean_channel(channel), external_id),
            ).fetchone()
        return _thread(row)

    def thread_by_external_any(self, *, channel: str, external_id: str) -> CareThread | None:
        """Legacy lookup without an account. Never use it for inbound routing."""
        with self._lock, self._session() as conn:
            row = conn.execute(
                "SELECT * FROM care_threads WHERE channel = ? AND external_id = ? ORDER BY id DESC LIMIT 1",
                (_clean_channel(channel), external_id),
            ).fetchone()
        return _thread(row) if row is not None else None

    def thread_by_external(
        self,
        *,
        tenant_id: int,
        channel: str,
        external_id: str,
        account_id: int | None = None,
    ) -> CareThread | None:
        with self._lock, self._session() as conn:
            if account_id is None:
                row = conn.execute(
                    "SELECT * FROM care_threads WHERE tenant_id = ? AND channel = ? AND external_id = ?",
                    (tenant_id, _clean_channel(channel), external_id),
                ).fetchone()
            else:
                row = conn.execute(
                    """
                    SELECT * FROM care_threads
                    WHERE tenant_id = ? AND channel = ? AND external_id = ? AND account_id = ?
                    """,
                    (tenant_id, _clean_channel(channel), external_id, account_id),
                ).fetchone()
        return _thread(row) if row is not None else None

    def set_thread_status(self, thread_id: int, *, status: str) -> None:
        with self._lock, self._session() as conn:
            conn.execute(
                "UPDATE care_threads SET status = ?, updated_at = ? WHERE id = ?",
                (status, now_iso(), thread_id),
            )

    def thread_for_session(
        self,
        session_id: str,
        *,
        tenant_id: int,
        channel: str | None = None,
    ) -> CareThread | None:
        with self._lock, self._session() as conn:
            if channel:
                row = conn.execute(
                    """
                    SELECT * FROM care_threads
                    WHERE dialogue_session_id = ? AND tenant_id = ? AND channel = ?
                    ORDER BY id DESC LIMIT 1
                    """,
                    (session_id, tenant_id, _clean_channel(channel)),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT * FROM care_threads WHERE dialogue_session_id = ? AND tenant_id = ? ORDER BY id DESC LIMIT 1",
                    (session_id, tenant_id),
                ).fetchone()
        return _thread(row) if row is not None else None

    # -- link tokens ------------------------------------------------------

    def create_link_token(
        self,
        *,
        tenant_id: int,
        profile_id: int,
        channel: str,
        session_id: str = "",
        ttl_minutes: int = 60,
        account_id: int = 0,
    ) -> str:
        raw = secrets.token_urlsafe(16)
        now = datetime.now(UTC)
        with self._lock, self._session() as conn:
            conn.execute(
                """
                INSERT INTO care_link_tokens (
                    token_hash, tenant_id, profile_id, account_id, session_id, channel, expires_at, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    _hash_token(raw),
                    tenant_id,
                    profile_id,
                    account_id or 0,
                    session_id,
                    _clean_channel(channel),
                    (now + timedelta(minutes=max(1, ttl_minutes))).isoformat(),
                    now.isoformat(),
                ),
            )
        return raw

    def consume_link_token(self, token: str, *, channel: str) -> dict[str, Any] | None:
        token_hash = _hash_token(token)
        now = datetime.now(UTC)
        with self._lock, self._session() as conn:
            row = conn.execute(
                "SELECT * FROM care_link_tokens WHERE token_hash = ? AND used_at = '' LIMIT 1",
                (token_hash,),
            ).fetchone()
            if row is None or _clean_channel(row["channel"]) != _clean_channel(channel):
                return None
            try:
                expires = datetime.fromisoformat(row["expires_at"])
            except ValueError:
                return None
            if expires.tzinfo is None:
                expires = expires.replace(tzinfo=UTC)
            if expires <= now:
                return None
            conn.execute("UPDATE care_link_tokens SET used_at = ? WHERE id = ?", (now.isoformat(), row["id"]))
        return dict(row)

    def remember_webhook_event(self, *, channel: str, event_id: str, account_id: int = 0) -> bool:
        """Return True when the event is new; False for a duplicate delivery."""
        if not event_id:
            return True
        with self._lock, self._session() as conn:
            cursor = conn.execute(
                """
                INSERT OR IGNORE INTO care_webhook_events (account_id, channel, event_id, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (account_id or 0, _clean_channel(channel), event_id, now_iso()),
            )
        return bool(cursor.rowcount)

    # -- events -----------------------------------------------------------

    def event(
        self,
        *,
        tenant_id: int,
        kind: str,
        profile_id: int | None = None,
        session_id: str = "",
        payload: dict[str, Any] | None = None,
    ) -> None:
        with self._lock, self._session() as conn:
            conn.execute(
                """
                INSERT INTO care_events (tenant_id, profile_id, session_id, kind, payload_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    tenant_id,
                    profile_id,
                    session_id,
                    kind,
                    json.dumps(payload or {}, ensure_ascii=False),
                    now_iso(),
                ),
            )

    # -- infrastructure ---------------------------------------------------

    @contextmanager
    def _session(self):
        conn = sqlite3.connect(self._path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 5000")
        # Some container filesystems fail to create SQLite temp files during
        # bulk UPDATEs ("unable to open database file"); the care DB is small.
        conn.execute("PRAGMA temp_store = MEMORY")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init(self) -> None:
        with self._lock, self._session() as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS care_profiles (
                    id INTEGER PRIMARY KEY,
                    tenant_id INTEGER NOT NULL,
                    status TEXT NOT NULL DEFAULT 'active',
                    name TEXT NOT NULL DEFAULT '',
                    role TEXT NOT NULL DEFAULT 'unknown',
                    preferred_channel TEXT NOT NULL DEFAULT '',
                    card_json TEXT NOT NULL DEFAULT '{}',
                    card_version INTEGER NOT NULL DEFAULT 0,
                    card_updated_at TEXT NOT NULL DEFAULT '',
                    card_source_message_id INTEGER NOT NULL DEFAULT 0,
                    last_activity_at TEXT NOT NULL DEFAULT '',
                    contact_asked_at TEXT NOT NULL DEFAULT '',
                    paused_until TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_care_profiles_tenant_activity
                    ON care_profiles (tenant_id, last_activity_at DESC);

                CREATE TABLE IF NOT EXISTS care_contacts (
                    id INTEGER PRIMARY KEY,
                    profile_id INTEGER NOT NULL REFERENCES care_profiles(id) ON DELETE CASCADE,
                    tenant_id INTEGER NOT NULL,
                    channel TEXT NOT NULL,
                    value TEXT NOT NULL,
                    normalized TEXT NOT NULL,
                    external_id TEXT NOT NULL DEFAULT '',
                    external_chat_id TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'unverified',
                    source TEXT NOT NULL DEFAULT 'widget',
                    verified_at TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE (tenant_id, channel, normalized)
                );
                CREATE INDEX IF NOT EXISTS idx_care_contacts_profile ON care_contacts (profile_id);

                CREATE TABLE IF NOT EXISTS care_profile_facts (
                    id INTEGER PRIMARY KEY,
                    tenant_id INTEGER NOT NULL,
                    profile_id INTEGER NOT NULL REFERENCES care_profiles(id) ON DELETE CASCADE,
                    key TEXT NOT NULL,
                    value TEXT NOT NULL,
                    confidence REAL NOT NULL DEFAULT 0.5,
                    source_session_id TEXT NOT NULL DEFAULT '',
                    source_message_id INTEGER,
                    quote TEXT NOT NULL DEFAULT '',
                    observed_at TEXT NOT NULL,
                    superseded_by INTEGER,
                    pinned INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_care_profile_facts_profile
                    ON care_profile_facts (profile_id, key, observed_at DESC);

                CREATE TABLE IF NOT EXISTS care_profile_revisions (
                    id INTEGER PRIMARY KEY,
                    tenant_id INTEGER NOT NULL,
                    profile_id INTEGER NOT NULL REFERENCES care_profiles(id) ON DELETE CASCADE,
                    version INTEGER NOT NULL,
                    card_json TEXT NOT NULL,
                    source TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE (profile_id, version)
                );

                CREATE TABLE IF NOT EXISTS care_consents (
                    id INTEGER PRIMARY KEY,
                    tenant_id INTEGER NOT NULL,
                    profile_id INTEGER NOT NULL REFERENCES care_profiles(id) ON DELETE CASCADE,
                    scope TEXT NOT NULL,
                    channel TEXT NOT NULL DEFAULT '',
                    granted INTEGER NOT NULL,
                    text_version TEXT NOT NULL,
                    source TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    revoked_at TEXT NOT NULL DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS idx_care_consents_profile
                    ON care_consents (profile_id, scope, channel, created_at DESC);

                CREATE TABLE IF NOT EXISTS care_profile_sessions (
                    profile_id INTEGER NOT NULL REFERENCES care_profiles(id) ON DELETE CASCADE,
                    session_id TEXT NOT NULL,
                    tenant_id INTEGER NOT NULL,
                    linked_at TEXT NOT NULL,
                    linked_by TEXT NOT NULL DEFAULT 'session',
                    PRIMARY KEY (profile_id, session_id)
                );
                CREATE INDEX IF NOT EXISTS idx_care_profile_sessions_session
                    ON care_profile_sessions (session_id);

                CREATE TABLE IF NOT EXISTS care_profile_tokens (
                    token_hash TEXT PRIMARY KEY,
                    profile_id INTEGER NOT NULL REFERENCES care_profiles(id) ON DELETE CASCADE,
                    tenant_id INTEGER NOT NULL,
                    expires_at TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS care_link_tokens (
                    id INTEGER PRIMARY KEY,
                    token_hash TEXT NOT NULL UNIQUE,
                    tenant_id INTEGER NOT NULL,
                    profile_id INTEGER NOT NULL REFERENCES care_profiles(id) ON DELETE CASCADE,
                    account_id INTEGER NOT NULL DEFAULT 0,
                    session_id TEXT NOT NULL DEFAULT '',
                    channel TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    used_at TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS care_threads (
                    id INTEGER PRIMARY KEY,
                    tenant_id INTEGER NOT NULL,
                    profile_id INTEGER NOT NULL REFERENCES care_profiles(id) ON DELETE CASCADE,
                    account_id INTEGER NOT NULL DEFAULT 0,
                    channel TEXT NOT NULL,
                    external_id TEXT NOT NULL,
                    external_chat_id TEXT NOT NULL DEFAULT '',
                    dialogue_session_id TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'active',
                    processing_until TEXT NOT NULL DEFAULT '',
                    last_inbound_at TEXT NOT NULL DEFAULT '',
                    last_outbound_at TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE (tenant_id, channel, external_id)
                );
                CREATE TABLE IF NOT EXISTS care_tasks (
                    id INTEGER PRIMARY KEY,
                    tenant_id INTEGER NOT NULL,
                    profile_id INTEGER,
                    session_id TEXT NOT NULL DEFAULT '',
                    kind TEXT NOT NULL,
                    due_at TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    attempts INTEGER NOT NULL DEFAULT 0,
                    max_attempts INTEGER NOT NULL DEFAULT 3,
                    lease_until TEXT NOT NULL DEFAULT '',
                    dedupe_key TEXT NOT NULL UNIQUE,
                    payload_json TEXT NOT NULL DEFAULT '{}',
                    last_error TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_care_tasks_due ON care_tasks (status, due_at);
                CREATE INDEX IF NOT EXISTS idx_care_tasks_profile ON care_tasks (profile_id, created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_care_tasks_session ON care_tasks (session_id, status);

                CREATE TABLE IF NOT EXISTS care_presence (
                    session_id TEXT PRIMARY KEY,
                    tenant_id INTEGER,
                    widget_open INTEGER NOT NULL DEFAULT 0,
                    visible INTEGER NOT NULL DEFAULT 0,
                    last_seen_at TEXT NOT NULL,
                    last_typing_at TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS care_messages (
                    id INTEGER PRIMARY KEY,
                    tenant_id INTEGER NOT NULL,
                    profile_id INTEGER,
                    thread_id INTEGER REFERENCES care_threads(id) ON DELETE SET NULL,
                    account_id INTEGER NOT NULL DEFAULT 0,
                    session_id TEXT NOT NULL DEFAULT '',
                    channel TEXT NOT NULL,
                    direction TEXT NOT NULL,
                    dialogue_message_id INTEGER,
                    external_message_id TEXT NOT NULL DEFAULT '',
                    kind TEXT NOT NULL DEFAULT 'dialog',
                    status TEXT NOT NULL DEFAULT 'stored',
                    text TEXT NOT NULL,
                    error TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_care_messages_session
                    ON care_messages (session_id, created_at);
                CREATE TABLE IF NOT EXISTS care_webhook_events (
                    account_id INTEGER NOT NULL DEFAULT 0,
                    channel TEXT NOT NULL,
                    event_id TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (account_id, channel, event_id)
                );

                CREATE TABLE IF NOT EXISTS care_events (
                    id INTEGER PRIMARY KEY,
                    tenant_id INTEGER NOT NULL,
                    profile_id INTEGER,
                    session_id TEXT NOT NULL DEFAULT '',
                    kind TEXT NOT NULL,
                    payload_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_care_events_tenant_created
                    ON care_events (tenant_id, created_at DESC);

                CREATE TABLE IF NOT EXISTS channel_accounts (
                    id INTEGER PRIMARY KEY,
                    key TEXT NOT NULL UNIQUE,
                    provider TEXT NOT NULL,
                    tenant_id INTEGER NOT NULL REFERENCES tenants(id),
                    owner TEXT NOT NULL DEFAULT 'platform',
                    status TEXT NOT NULL DEFAULT 'draft',
                    mode TEXT NOT NULL DEFAULT 'mock',
                    display_name TEXT NOT NULL DEFAULT '',
                    credentials_ref TEXT NOT NULL DEFAULT '',
                    config_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_channel_accounts_tenant
                    ON channel_accounts (tenant_id, provider);

                CREATE TABLE IF NOT EXISTS tenant_channels (
                    id INTEGER PRIMARY KEY,
                    tenant_id INTEGER NOT NULL REFERENCES tenants(id),
                    account_id INTEGER NOT NULL UNIQUE REFERENCES channel_accounts(id) ON DELETE CASCADE,
                    channel TEXT NOT NULL,
                    address TEXT NOT NULL DEFAULT '',
                    enabled INTEGER NOT NULL DEFAULT 0,
                    presentation_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_tenant_channels_tenant
                    ON tenant_channels (tenant_id, channel);

                CREATE TABLE IF NOT EXISTS mail_sync_state (
                    account_id INTEGER PRIMARY KEY REFERENCES channel_accounts(id) ON DELETE CASCADE,
                    uidvalidity TEXT NOT NULL DEFAULT '',
                    last_uid INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS care_settings (
                    tenant_id INTEGER PRIMARY KEY,
                    enabled INTEGER NOT NULL DEFAULT 0,
                    nudge_enabled INTEGER NOT NULL DEFAULT 1,
                    contact_ask_enabled INTEGER NOT NULL DEFAULT 1,
                    outreach_enabled INTEGER NOT NULL DEFAULT 0,
                    shadow_mode INTEGER NOT NULL DEFAULT 1,
                    timezone TEXT NOT NULL DEFAULT 'Europe/Moscow',
                    quiet_start TEXT NOT NULL DEFAULT '21:00',
                    quiet_end TEXT NOT NULL DEFAULT '10:00',
                    nudge_delay_seconds INTEGER NOT NULL DEFAULT 180,
                    contact_ask_delay_seconds INTEGER NOT NULL DEFAULT 600,
                    max_nudges_per_session INTEGER NOT NULL DEFAULT 2,
                    contact_ask_cooldown_days INTEGER NOT NULL DEFAULT 7,
                    max_outreach_per_week INTEGER NOT NULL DEFAULT 2,
                    intro_text TEXT NOT NULL DEFAULT '',
                    welcome_text TEXT NOT NULL DEFAULT '',
                    sms_enabled INTEGER NOT NULL DEFAULT 0,
                    sms_sender TEXT NOT NULL DEFAULT '',
                    sms_max_chars INTEGER NOT NULL DEFAULT 160,
                    channel_priority_json TEXT NOT NULL DEFAULT '["max","vk","sms","email"]',
                    updated_at TEXT NOT NULL
                );
                """
            )
            for table in ("care_threads", "care_messages", "care_link_tokens"):
                columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
                if "account_id" not in columns:
                    conn.execute(
                        f"ALTER TABLE {table} ADD COLUMN account_id INTEGER NOT NULL DEFAULT 0"
                    )
            webhook_columns = {row[1] for row in conn.execute("PRAGMA table_info(care_webhook_events)")}
            if "account_id" not in webhook_columns:
                conn.execute('DROP TABLE IF EXISTS "care_webhook_events_legacy"')
                conn.execute("ALTER TABLE care_webhook_events RENAME TO care_webhook_events_legacy")
                conn.execute(
                    """
                    CREATE TABLE care_webhook_events (
                        account_id INTEGER NOT NULL DEFAULT 0,
                        channel TEXT NOT NULL,
                        event_id TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        PRIMARY KEY (account_id, channel, event_id)
                    )
                    """
                )
                conn.execute(
                    """
                    INSERT OR IGNORE INTO care_webhook_events (account_id, channel, event_id, created_at)
                    SELECT 0, channel, event_id, created_at FROM care_webhook_events_legacy
                    """
                )
                # SQLite needs a commit between the rename/insert and DROP TABLE;
                # without it the drop inside the implicit transaction fails with
                # "unable to open database file" on some builds.
                conn.commit()
                conn.execute('DROP TABLE "care_webhook_events_legacy"')
            conn.commit()
            conn.execute("DROP INDEX IF EXISTS idx_care_messages_external")
            conn.execute(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS idx_care_messages_external
                ON care_messages (account_id, channel, external_message_id)
                WHERE external_message_id <> ''
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_care_threads_account
                ON care_threads (account_id, channel, external_id)
                """
            )
            settings_columns = {row[1] for row in conn.execute("PRAGMA table_info(care_settings)")}
            if "welcome_text" not in settings_columns:
                conn.execute("ALTER TABLE care_settings ADD COLUMN welcome_text TEXT NOT NULL DEFAULT ''")
            profile_columns = {row[1] for row in conn.execute("PRAGMA table_info(care_profiles)")}
            if "card_source_message_id" not in profile_columns:
                conn.execute(
                    "ALTER TABLE care_profiles ADD COLUMN card_source_message_id INTEGER NOT NULL DEFAULT 0"
                )


def _settings(row: sqlite3.Row) -> CareSettings:
    try:
        priority = tuple(json.loads(row["channel_priority_json"] or "[]"))
    except (json.JSONDecodeError, TypeError):
        priority = ("max", "vk", "sms", "email")
    return CareSettings(
        tenant_id=int(row["tenant_id"]),
        enabled=bool(row["enabled"]),
        nudge_enabled=bool(row["nudge_enabled"]),
        contact_ask_enabled=bool(row["contact_ask_enabled"]),
        outreach_enabled=bool(row["outreach_enabled"]),
        shadow_mode=bool(row["shadow_mode"]),
        timezone=row["timezone"] or "Europe/Moscow",
        quiet_start=row["quiet_start"] or "21:00",
        quiet_end=row["quiet_end"] or "10:00",
        nudge_delay_seconds=int(row["nudge_delay_seconds"]),
        contact_ask_delay_seconds=int(row["contact_ask_delay_seconds"]),
        max_nudges_per_session=int(row["max_nudges_per_session"]),
        contact_ask_cooldown_days=int(row["contact_ask_cooldown_days"]),
        max_outreach_per_week=int(row["max_outreach_per_week"]),
        intro_text=row["intro_text"] or DEFAULT_INTRO,
        welcome_text=row["welcome_text"] or DEFAULT_WELCOME,
        sms_enabled=bool(row["sms_enabled"]),
        sms_sender=row["sms_sender"] or "",
        sms_max_chars=int(row["sms_max_chars"]),
        channel_priority=priority or ("max", "vk", "sms", "email"),
        updated_at=row["updated_at"] or "",
    )


def _profile(row: sqlite3.Row | None) -> CareProfile | None:
    if row is None:
        return None
    return CareProfile(
        id=int(row["id"]),
        tenant_id=int(row["tenant_id"]),
        status=row["status"],
        name=row["name"],
        role=row["role"],
        preferred_channel=row["preferred_channel"],
        card_json=row["card_json"],
        card_version=int(row["card_version"]),
        card_updated_at=row["card_updated_at"],
        last_activity_at=row["last_activity_at"],
        contact_asked_at=row["contact_asked_at"],
        paused_until=row["paused_until"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _contact(row: sqlite3.Row) -> CareContact:
    return CareContact(
        id=int(row["id"]),
        profile_id=int(row["profile_id"]),
        tenant_id=int(row["tenant_id"]),
        channel=_contact_channel(row["channel"]),
        value=row["value"],
        normalized=row["normalized"],
        external_id=row["external_id"],
        external_chat_id=row["external_chat_id"],
        status=row["status"],
        source=row["source"],
        verified_at=row["verified_at"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _consent(row: sqlite3.Row) -> CareConsent:
    return CareConsent(
        id=int(row["id"]),
        profile_id=int(row["profile_id"]),
        tenant_id=int(row["tenant_id"]),
        scope=row["scope"],
        channel=row["channel"],
        granted=bool(row["granted"]),
        text_version=row["text_version"],
        source=row["source"],
        created_at=row["created_at"],
        revoked_at=row["revoked_at"],
    )


def _task(row: sqlite3.Row) -> CareTask:
    try:
        payload = json.loads(row["payload_json"] or "{}")
    except json.JSONDecodeError:
        payload = {}
    return CareTask(
        id=int(row["id"]),
        tenant_id=int(row["tenant_id"]),
        profile_id=int(row["profile_id"]) if row["profile_id"] is not None else None,
        session_id=row["session_id"],
        kind=row["kind"],
        due_at=row["due_at"],
        status=row["status"],
        attempts=int(row["attempts"]),
        max_attempts=int(row["max_attempts"]),
        lease_until=row["lease_until"],
        dedupe_key=row["dedupe_key"],
        payload=payload if isinstance(payload, dict) else {},
        last_error=row["last_error"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _presence(row: sqlite3.Row) -> CarePresence:
    return CarePresence(
        session_id=row["session_id"],
        tenant_id=row["tenant_id"],
        widget_open=bool(row["widget_open"]),
        visible=bool(row["visible"]),
        last_seen_at=row["last_seen_at"],
        last_typing_at=row["last_typing_at"],
    )


def _message(row: sqlite3.Row) -> CareMessage:
    return CareMessage(
        id=int(row["id"]),
        tenant_id=int(row["tenant_id"]),
        profile_id=int(row["profile_id"]) if row["profile_id"] is not None else None,
        thread_id=int(row["thread_id"]) if row["thread_id"] is not None else None,
        session_id=row["session_id"],
        channel=_clean_channel(row["channel"]),
        direction=row["direction"],
        dialogue_message_id=int(row["dialogue_message_id"]) if row["dialogue_message_id"] is not None else None,
        external_message_id=row["external_message_id"],
        kind=row["kind"],
        status=row["status"],
        text=row["text"],
        error=row["error"],
        created_at=row["created_at"],
        account_id=int(row["account_id"] or 0) if "account_id" in row.keys() else 0,
    )


def _delivery(row: sqlite3.Row) -> CareDelivery:
    return CareDelivery(
        status=row["status"],
        kind=row["kind"],
        external_message_id=row["external_message_id"],
        error=row["error"],
        care_message_id=int(row["id"]),
        channel=row["channel"],
        direction=row["direction"],
        created_at=row["created_at"],
    )


def _thread(row: sqlite3.Row) -> CareThread:
    return CareThread(
        id=int(row["id"]),
        tenant_id=int(row["tenant_id"]),
        profile_id=int(row["profile_id"]),
        channel=_clean_channel(row["channel"]),
        external_id=row["external_id"],
        external_chat_id=row["external_chat_id"],
        dialogue_session_id=row["dialogue_session_id"],
        status=row["status"],
        processing_until=row["processing_until"],
        last_inbound_at=row["last_inbound_at"],
        last_outbound_at=row["last_outbound_at"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        account_id=int(row["account_id"] or 0) if "account_id" in row.keys() else 0,
    )


def _json_dict(value: str | None) -> dict:
    try:
        parsed = json.loads(value or "{}")
    except (json.JSONDecodeError, TypeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _account(row: sqlite3.Row) -> ChannelAccount:
    return ChannelAccount(
        id=int(row["id"]),
        key=row["key"],
        provider=(row["provider"] or "").strip().lower(),
        tenant_id=int(row["tenant_id"]),
        owner=row["owner"] or "platform",
        status=row["status"] or "draft",
        mode=row["mode"] or "mock",
        display_name=row["display_name"] or "",
        credentials_ref=row["credentials_ref"] or "",
        config=_json_dict(row["config_json"]),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _tenant_channel(row: sqlite3.Row) -> TenantChannel:
    return TenantChannel(
        id=int(row["id"]),
        tenant_id=int(row["tenant_id"]),
        account_id=int(row["account_id"]),
        channel=_clean_channel(row["channel"]),
        address=row["address"] or "",
        enabled=bool(row["enabled"]),
        presentation=_json_dict(row["presentation_json"]),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _clean_channel(value: str | None) -> str:
    channel = (value or "").strip().lower()
    return channel if channel in {"widget", "max", "vk", "sms", "email"} else "widget"


def _contact_channel(value: str | None) -> str:
    channel = (value or "").strip().lower()
    return channel if channel in {"phone", "email", "max", "telegram", "vk"} else "max"


def _max_status(current: str, candidate: str) -> str:
    order = {"blocked": 5, "bound": 4, "invited": 3, "unverified": 2, "invalid": 1, "resolved": 4, "messaged": 3, "privacy_restricted": 2}
    return candidate if order.get(candidate, 0) >= order.get(current, 0) else current


def _hash_token(raw: str) -> str:
    return hashlib.sha256(raw.strip().encode("utf-8")).hexdigest()
