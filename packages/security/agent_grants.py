"""Short-lived opaque grants for the agent quality API.

A grant is issued by a tenant administrator, exchanged once for a bearer token
and expires after 60 minutes.  Only hashes of the claim code and token are
stored; the plaintext values are shown once by the issuing API call or the
exchange response.  The same SQLite database as the platform registry is used
so that tenant scoping and operational backups stay in one place.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Iterable

ALLOWED_SCOPES = ("quality:read", "quality:propose", "quality:evaluate")
TOKEN_TTL = timedelta(minutes=60)
CLAIM_TTL = timedelta(minutes=5)
ALLOWED_CONSTRAINTS = frozenset({"session_id", "message_id", "incident_id", "channel"})


class AgentGrantError(Exception):
    """Base class for grant lifecycle errors."""


class InvalidScopeError(AgentGrantError):
    pass


class InvalidConstraintsError(AgentGrantError):
    pass


class InvalidClaimError(AgentGrantError):
    pass


class ClaimExpiredError(AgentGrantError):
    pass


class ClaimUsedError(AgentGrantError):
    pass


class TokenInvalidError(AgentGrantError):
    pass


class TokenExpiredError(AgentGrantError):
    pass


class GrantRevokedError(AgentGrantError):
    pass


def _now() -> datetime:
    return datetime.now(UTC)


def _aware(value: datetime | None) -> datetime:
    if value is None:
        return _now()
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _parse(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class AgentGrant:
    id: str
    tenant_id: int
    issued_by: str
    reason: str
    scopes: tuple[str, ...]
    constraints: dict[str, Any]
    claim_expires_at: datetime
    token_expires_at: datetime | None
    claim_used_at: datetime | None
    revoked_at: datetime | None
    created_at: datetime

    def status_at(self, now: datetime | None = None) -> str:
        moment = _aware(now)
        if self.revoked_at is not None:
            return "revoked"
        if self.claim_used_at is None:
            return "pending_claim" if self.claim_expires_at > moment else "expired"
        if self.token_expires_at is None:
            return "expired"
        return "active" if self.token_expires_at > moment else "expired"

    def has_scope(self, scope: str) -> bool:
        return scope in self.scopes


@dataclass(frozen=True)
class IssuedAgentGrant:
    grant: AgentGrant
    claim_code: str


@dataclass(frozen=True)
class ExchangedAgentGrant:
    grant: AgentGrant
    access_token: str


def _clean_scopes(scopes: Iterable[str]) -> tuple[str, ...]:
    cleaned: list[str] = []
    for scope in scopes:
        value = str(scope).strip()
        if value not in ALLOWED_SCOPES:
            raise InvalidScopeError(f"Неизвестный scope: {value!r}")
        if value not in cleaned:
            cleaned.append(value)
    if not cleaned:
        raise InvalidScopeError("Нужен хотя бы один scope")
    return tuple(cleaned)


def _clean_constraints(raw: dict[str, Any] | None) -> dict[str, Any]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise InvalidConstraintsError("constraints должен быть объектом")
    unknown = set(raw) - ALLOWED_CONSTRAINTS
    if unknown:
        raise InvalidConstraintsError(
            "Неизвестные ограничения: " + ", ".join(sorted(unknown))
        )
    cleaned: dict[str, Any] = {}
    for key, value in raw.items():
        if value is None:
            continue
        if key == "message_id":
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise InvalidConstraintsError("message_id должен быть положительным целым")
            cleaned[key] = value
            continue
        if not isinstance(value, str) or not value.strip():
            raise InvalidConstraintsError(f"{key} должен быть непустой строкой")
        if len(value) > 128:
            raise InvalidConstraintsError(f"{key} слишком длинный")
        cleaned[key] = value.strip()
    if "message_id" in cleaned and "session_id" not in cleaned:
        raise InvalidConstraintsError("message_id требует session_id")
    return cleaned


class AgentGrantStore:
    def __init__(self, db_path: Path) -> None:
        self._path = db_path
        self._lock = threading.RLock()
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._init()

    @contextmanager
    def _session(self):
        conn = sqlite3.connect(self._path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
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
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS agent_grants (
                    id TEXT PRIMARY KEY,
                    tenant_id INTEGER NOT NULL REFERENCES tenants(id),
                    issued_by TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    scopes_json TEXT NOT NULL,
                    constraints_json TEXT NOT NULL DEFAULT '{}',
                    claim_hash TEXT NOT NULL UNIQUE,
                    token_hash TEXT UNIQUE,
                    claim_expires_at TEXT NOT NULL,
                    token_expires_at TEXT,
                    claim_used_at TEXT,
                    revoked_at TEXT,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_agent_grants_tenant_created
                    ON agent_grants (tenant_id, created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_agent_grants_token
                    ON agent_grants (token_hash);
                CREATE TABLE IF NOT EXISTS agent_access_events (
                    id INTEGER PRIMARY KEY,
                    tenant_id INTEGER,
                    grant_id TEXT,
                    actor_type TEXT NOT NULL DEFAULT 'unknown',
                    actor_id TEXT NOT NULL DEFAULT '',
                    action TEXT NOT NULL,
                    method TEXT NOT NULL DEFAULT '',
                    path TEXT NOT NULL DEFAULT '',
                    status_code INTEGER NOT NULL DEFAULT 0,
                    object_ids_json TEXT NOT NULL DEFAULT '[]',
                    ip TEXT NOT NULL DEFAULT '',
                    user_agent TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_agent_events_tenant_created
                    ON agent_access_events (tenant_id, created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_agent_events_grant_created
                    ON agent_access_events (grant_id, created_at DESC);
                """
            )

    def create_grant(
        self,
        *,
        tenant_id: int,
        issued_by: str,
        reason: str,
        scopes: Iterable[str],
        constraints: dict[str, Any] | None = None,
        now: datetime | None = None,
    ) -> IssuedAgentGrant:
        reason = (reason or "").strip()
        issued_by = (issued_by or "").strip()
        if not reason:
            raise AgentGrantError("Укажите причину выдачи доступа")
        if len(reason) > 500:
            raise AgentGrantError("Причина слишком длинная")
        if not issued_by:
            raise AgentGrantError("Не удалось определить, кто выдал доступ")
        clean_scopes = _clean_scopes(scopes)
        clean_constraints = _clean_constraints(constraints)
        moment = _aware(now)
        grant_id = "agr_" + uuid.uuid4().hex
        claim_code = "agc_" + secrets.token_urlsafe(32)
        claim_hash = _digest(claim_code)
        claim_expires_at = moment + CLAIM_TTL
        created_at = moment
        with self._lock, self._session() as conn:
            conn.execute(
                """
                INSERT INTO agent_grants (
                    id, tenant_id, issued_by, reason, scopes_json, constraints_json,
                    claim_hash, claim_expires_at, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    grant_id,
                    tenant_id,
                    issued_by,
                    reason,
                    json.dumps(list(clean_scopes), ensure_ascii=False),
                    json.dumps(clean_constraints, ensure_ascii=False),
                    claim_hash,
                    _iso(claim_expires_at),
                    _iso(created_at),
                ),
            )
            row = conn.execute("SELECT * FROM agent_grants WHERE id = ?", (grant_id,)).fetchone()
        return IssuedAgentGrant(grant=self._row(row), claim_code=claim_code)

    def exchange_claim(
        self,
        claim_code: str,
        *,
        now: datetime | None = None,
    ) -> ExchangedAgentGrant:
        if not claim_code:
            raise InvalidClaimError("Пустой claim-код")
        moment = _aware(now)
        claim_hash = _digest(claim_code)
        with self._lock, self._session() as conn:
            row = conn.execute(
                "SELECT * FROM agent_grants WHERE claim_hash = ?", (claim_hash,)
            ).fetchone()
            if row is None:
                raise InvalidClaimError("Claim-код не найден")
            grant = self._row(row)
            if grant.revoked_at is not None:
                raise GrantRevokedError("Доступ отозван")
            if grant.claim_used_at is not None:
                raise ClaimUsedError("Claim-код уже использован")
            if grant.claim_expires_at <= moment:
                raise ClaimExpiredError("Срок действия claim-кода истёк")
            access_token = "agt_" + secrets.token_urlsafe(32)
            token_hash = _digest(access_token)
            token_expires_at = moment + TOKEN_TTL
            cursor = conn.execute(
                """
                UPDATE agent_grants
                SET claim_used_at = ?, token_hash = ?, token_expires_at = ?
                WHERE id = ? AND claim_used_at IS NULL AND revoked_at IS NULL
                """,
                (
                    _iso(moment),
                    token_hash,
                    _iso(token_expires_at),
                    grant.id,
                ),
            )
            if cursor.rowcount != 1:
                raise ClaimUsedError("Claim-код уже использован")
            row = conn.execute("SELECT * FROM agent_grants WHERE id = ?", (grant.id,)).fetchone()
        return ExchangedAgentGrant(grant=self._row(row), access_token=access_token)

    def resolve_token(
        self,
        access_token: str,
        *,
        now: datetime | None = None,
    ) -> AgentGrant:
        if not access_token:
            raise TokenInvalidError("Пустой токен")
        moment = _aware(now)
        token_hash = _digest(access_token)
        with self._lock, self._session() as conn:
            row = conn.execute(
                "SELECT * FROM agent_grants WHERE token_hash = ?", (token_hash,)
            ).fetchone()
        if row is None:
            raise TokenInvalidError("Токен не найден")
        grant = self._row(row)
        if grant.revoked_at is not None:
            raise GrantRevokedError("Доступ отозван")
        if grant.claim_used_at is None or grant.token_expires_at is None:
            raise TokenInvalidError("Токен ещё не выдан")
        if grant.token_expires_at <= moment:
            raise TokenExpiredError("Срок действия токена истёк")
        return grant

    def list_grants(self, tenant_id: int, *, limit: int = 100) -> list[AgentGrant]:
        limit = max(1, min(int(limit), 500))
        with self._lock, self._session() as conn:
            rows = conn.execute(
                """
                SELECT * FROM agent_grants
                WHERE tenant_id = ?
                ORDER BY created_at DESC, id DESC
                LIMIT ?
                """,
                (tenant_id, limit),
            ).fetchall()
        return [self._row(row) for row in rows]

    def get_grant(self, tenant_id: int, grant_id: str) -> AgentGrant | None:
        with self._lock, self._session() as conn:
            row = conn.execute(
                "SELECT * FROM agent_grants WHERE id = ? AND tenant_id = ?",
                (grant_id, tenant_id),
            ).fetchone()
        return self._row(row) if row else None

    def revoke_grant(
        self,
        tenant_id: int,
        grant_id: str,
        *,
        now: datetime | None = None,
    ) -> bool:
        moment = _aware(now)
        with self._lock, self._session() as conn:
            row = conn.execute(
                "SELECT id, revoked_at FROM agent_grants WHERE id = ? AND tenant_id = ?",
                (grant_id, tenant_id),
            ).fetchone()
            if row is None:
                return False
            if row["revoked_at"] is None:
                conn.execute(
                    "UPDATE agent_grants SET revoked_at = ? WHERE id = ?",
                    (_iso(moment), grant_id),
                )
        return True

    def record_event(
        self,
        *,
        tenant_id: int | None,
        grant_id: str | None,
        actor_type: str,
        actor_id: str,
        action: str,
        method: str = "",
        path: str = "",
        status_code: int = 0,
        object_ids: Iterable[str | int] | None = None,
        ip: str = "",
        user_agent: str = "",
        now: datetime | None = None,
    ) -> None:
        moment = _aware(now)
        ids = [str(item) for item in (object_ids or ())]
        with self._lock, self._session() as conn:
            conn.execute(
                """
                INSERT INTO agent_access_events (
                    tenant_id, grant_id, actor_type, actor_id, action, method, path,
                    status_code, object_ids_json, ip, user_agent, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    tenant_id,
                    grant_id,
                    actor_type or "unknown",
                    actor_id or "",
                    action,
                    (method or "")[:16],
                    (path or "")[:500],
                    int(status_code),
                    json.dumps(ids, ensure_ascii=False),
                    (ip or "")[:128],
                    (user_agent or "")[:500],
                    _iso(moment),
                ),
            )

    def list_events(
        self,
        *,
        tenant_id: int | None = None,
        grant_id: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 500))
        clauses: list[str] = []
        params: list[Any] = []
        if tenant_id is not None:
            clauses.append("tenant_id = ?")
            params.append(tenant_id)
        if grant_id is not None:
            clauses.append("grant_id = ?")
            params.append(grant_id)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        with self._lock, self._session() as conn:
            rows = conn.execute(
                f"SELECT * FROM agent_access_events{where} ORDER BY id DESC LIMIT ?",
                (*params, limit),
            ).fetchall()
        return [dict(row) for row in rows]

    @staticmethod
    def _row(row: sqlite3.Row) -> AgentGrant:
        return AgentGrant(
            id=row["id"],
            tenant_id=int(row["tenant_id"]),
            issued_by=row["issued_by"],
            reason=row["reason"],
            scopes=tuple(json.loads(row["scopes_json"])),
            constraints=json.loads(row["constraints_json"]),
            claim_expires_at=_parse(row["claim_expires_at"]),
            token_expires_at=_parse(row["token_expires_at"]) if row["token_expires_at"] else None,
            claim_used_at=_parse(row["claim_used_at"]) if row["claim_used_at"] else None,
            revoked_at=_parse(row["revoked_at"]) if row["revoked_at"] else None,
            created_at=_parse(row["created_at"]),
        )
