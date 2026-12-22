"""Read-only agent API: capabilities, link resolution and Evidence Bundle."""

from __future__ import annotations

import hashlib
import re
from datetime import UTC, datetime
from typing import Any, Literal
from urllib.parse import quote

from fastapi import APIRouter, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from apps.api.app.agent_auth import (
    agent_grant_from_request,
    require_agent_object,
    require_agent_scope,
)
from apps.api.app.agent_errors import AgentApiError
from apps.api.app.deps import get_dialogue_store, get_platform_store
from packages.platform.store import Tenant
from packages.quality.bundle import (
    BUNDLE_MAX_BYTES,
    BUNDLE_SCHEMA_VERSION,
    assistant_candidates,
    build_bundle,
    find_message,
)
from packages.quality.errors import QualityError
from packages.quality.resolve import QualityTarget, parse_quality_link
from packages.rag import trace_cache
from packages.rag.trace_cache import TraceCacheError
from packages.security.agent_grants import ALLOWED_SCOPES, AgentGrant

router = APIRouter(prefix="/v1/agent", tags=["agent-quality"])
API_VERSION = "2026-12-22"
PLAYBOOK_VERSION = "2"
RESOLVE_CANDIDATE_LIMIT = 20
SESSION_LIST_DEFAULT_LIMIT = 30
SESSION_LIST_MAX_LIMIT = 100
_SESSION_CHANNELS = ("widget", "max", "vk", "sms", "email")
_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9-]{8,64}$")
_DATE_ONLY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class TenantRef(BaseModel):
    id: int
    slug: str
    name: str


class GrantInfo(BaseModel):
    id: str
    scopes: list[str]
    constraints: dict[str, Any]
    token_expires_at: str | None


class CapabilityTool(BaseModel):
    name: str
    scope: str
    method: str
    path: str
    description: str


class CapabilitiesResponse(BaseModel):
    api_version: str
    schema_versions: dict[str, int]
    scopes: list[str]
    tools: list[CapabilityTool]
    limits: dict[str, int]
    playbook: dict[str, str]
    mcp: dict[str, bool]
    tenant: TenantRef
    grant: GrantInfo


class ResolveRequest(BaseModel):
    url: str | None = Field(default=None, max_length=2048)
    session_id: str | None = Field(default=None, min_length=1, max_length=128)
    message_id: int | None = Field(default=None, ge=1)


class AssistantMessageCandidate(BaseModel):
    message_id: int
    created_at: str
    channel: str
    trace_available: bool
    preview: str


class ResolveResponse(BaseModel):
    tenant: TenantRef
    session_id: str
    message_id: int | None
    message_role: str | None
    message_created_at: str | None
    trace_available: bool | None
    bundle_url: str | None
    selection: Literal["message", "session_candidates"]
    latest_assistant_message_id: int | None
    assistant_messages: list[AssistantMessageCandidate] = Field(default_factory=list)


class AgentSessionSummary(BaseModel):
    session_id: str
    created_at: str
    updated_at: str
    channels: list[str]
    last_channel: str
    message_count: int
    preview: str


class AgentSessionsResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    tenant: TenantRef
    from_at: str = Field(..., alias="from")
    to: str
    channel: str | None
    limit: int
    items: list[AgentSessionSummary]
    next_cursor: str | None
    has_more: bool


def _tenant(grant: AgentGrant) -> Tenant:
    tenant = get_platform_store().get_by_id(grant.tenant_id)
    if tenant is None:
        raise AgentApiError(
            status_code=403,
            code="TENANT_NOT_ACTIVE",
            message="Организация недоступна для агентского доступа",
            hint="Проверьте статус организации",
        )
    return tenant


def _tenant_ref(tenant: Tenant) -> TenantRef:
    return TenantRef(id=tenant.id, slug=tenant.slug, name=tenant.name)


def _grant_info(grant: AgentGrant) -> GrantInfo:
    return GrantInfo(
        id=grant.id,
        scopes=list(grant.scopes),
        constraints=grant.constraints,
        token_expires_at=grant.token_expires_at.isoformat() if grant.token_expires_at else None,
    )


def _quality_error(exc: QualityError) -> AgentApiError:
    return AgentApiError(
        status_code=exc.status_code,
        code=exc.code,
        message=exc.message,
        details=exc.details,
        hint=exc.hint,
    )


def _load_dialogue(tenant_id: int, session_id: str):
    dialogue = get_dialogue_store().get(session_id, tenant_id=tenant_id)
    if dialogue is None:
        raise QualityError(
            "SESSION_NOT_FOUND",
            "Диалог не найден",
            details={"session_id": session_id},
            hint="Проверьте session_id или ссылку из админки",
        )
    return dialogue


def _trace_ids(tenant: Tenant, session_id: str) -> set[int]:
    try:
        return trace_cache.available_ids(tenant.slug, session_id)
    except TraceCacheError:
        return set()


def _load_trace(
    tenant: Tenant,
    session_id: str,
    message_id: int,
) -> tuple[dict[str, Any], str, str] | None:
    try:
        path = trace_cache.path_for(tenant.slug, session_id, message_id)
    except TraceCacheError:
        return None
    if not path.exists():
        return None
    try:
        raw = path.read_bytes()
        trace = trace_cache.get(tenant.slug, session_id, message_id)
    except (OSError, ValueError, TraceCacheError) as exc:
        raise QualityError(
            "TRACE_UNREADABLE",
            "Файл трейса повреждён или недоступен",
            status_code=500,
            details={"session_id": session_id, "message_id": message_id},
            hint="Сообщите инженеру платформы",
        ) from exc
    if trace is None:
        return None
    sha256 = hashlib.sha256(raw).hexdigest()
    storage_ref = f"trace_cache:{tenant.slug}/{session_id}/{message_id}.json"
    return trace, sha256, storage_ref


def _bundle_url(session_id: str, message_id: int) -> str:
    return f"/v1/agent/answers/{quote(session_id, safe='')}/{message_id}/bundle"


def _parse_iso(value: str, field: str, *, end_of_day: bool) -> datetime:
    raw = value.strip()
    if not raw:
        raise AgentApiError(
            status_code=400,
            code="INVALID_TIME",
            message=f"Поле {field} обязательно",
            details={"field": field},
            hint="Передайте ISO-8601 в UTC, например 2026-12-22T23:59:59Z",
        )
    date_only = bool(_DATE_ONLY_RE.fullmatch(raw))
    normalized = raw[:-1] + "+00:00" if raw.endswith(("Z", "z")) else raw
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise AgentApiError(
            status_code=400,
            code="INVALID_TIME",
            message=f"Поле {field} не является ISO-8601 временем",
            details={"field": field},
            hint="Используйте UTC, например 2026-12-22T23:59:59Z",
        ) from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    parsed = parsed.astimezone(UTC)
    if date_only:
        if end_of_day:
            parsed = parsed.replace(hour=23, minute=59, second=59, microsecond=999999)
        else:
            parsed = parsed.replace(hour=0, minute=0, second=0, microsecond=0)
    return parsed


def _parse_period(from_value: str, to_value: str) -> tuple[str, str]:
    since = _parse_iso(from_value, "from", end_of_day=False)
    until = _parse_iso(to_value, "to", end_of_day=True)
    if since > until:
        raise AgentApiError(
            status_code=400,
            code="INVALID_TIME_RANGE",
            message="Начало периода позже окончания",
            details={"from": since.isoformat(), "to": until.isoformat()},
            hint="Проверьте from и to; период трактуется по последней активности сессии",
        )
    return since.isoformat(), until.isoformat()


def _session_channel(grant: AgentGrant, requested: str | None) -> str | None:
    grant_channel = grant.constraints.get("channel")
    requested_channel = (requested or "").strip().lower() or None
    if grant_channel is not None:
        if requested_channel and requested_channel != grant_channel:
            raise AgentApiError(
                status_code=404,
                code="OBJECT_NOT_ALLOWED",
                message="Канал вне выданного доступа",
                details={"constraint": "channel"},
                hint="Уберите параметр channel или запросите grant на нужный канал",
            )
        return str(grant_channel)
    if requested_channel is None:
        return None
    if requested_channel not in _SESSION_CHANNELS:
        raise AgentApiError(
            status_code=400,
            code="INVALID_CHANNEL",
            message="Неизвестный канал",
            details={"channel": requested_channel, "allowed": list(_SESSION_CHANNELS)},
            hint="Канал должен быть одним из: widget, max, vk, sms, email",
        )
    return requested_channel


def _reject_object_scoped_list(grant: AgentGrant) -> None:
    for key in ("session_id", "message_id", "incident_id"):
        if grant.constraints.get(key) is not None:
            raise AgentApiError(
                status_code=404,
                code="OBJECT_NOT_ALLOWED",
                message="Список сессий недоступен для grant, ограниченного конкретным объектом",
                details={"constraint": key},
                hint="Запросите отдельный tenant-wide grant с quality:read",
            )


def _validate_cursor(cursor: str | None) -> str | None:
    if not cursor:
        return None
    stamp, separator, session_id = cursor.partition("|")
    if not separator or not stamp or not _SESSION_ID_RE.fullmatch(session_id):
        raise AgentApiError(
            status_code=400,
            code="INVALID_CURSOR",
            message="Некорректный cursor",
            details={},
            hint="Передайте next_cursor из предыдущего ответа без изменений",
        )
    try:
        _parse_iso(stamp, "cursor", end_of_day=False)
    except AgentApiError as exc:
        raise AgentApiError(
            status_code=400,
            code="INVALID_CURSOR",
            message="Некорректный cursor",
            details={},
            hint="Передайте next_cursor из предыдущего ответа без изменений",
        ) from exc
    return cursor


@router.get("/capabilities", response_model=CapabilitiesResponse)
def capabilities(request: Request) -> CapabilitiesResponse:
    grant = agent_grant_from_request(request)
    tenant = _tenant(grant)
    tools: list[CapabilityTool] = [
        CapabilityTool(
            name="quality.capabilities",
            scope="authenticated",
            method="GET",
            path="/v1/agent/capabilities",
            description="Версии контракта, доступные инструменты и лимиты",
        )
    ]
    if grant.has_scope("quality:read"):
        tools.extend(
            [
                CapabilityTool(
                    name="quality.resolve_link",
                    scope="quality:read",
                    method="POST",
                    path="/v1/agent/resolve",
                    description="Результат ссылки из админки: сессия, сообщение и наличие трейса",
                ),
                CapabilityTool(
                    name="quality.get_bundle",
                    scope="quality:read",
                    method="GET",
                    path="/v1/agent/answers/{session_id}/{message_id}/bundle",
                    description="Полный снимок ответа: трейс, конфигурация, чанки, источники",
                ),
                CapabilityTool(
                    name="quality.list_sessions",
                    scope="quality:read",
                    method="GET",
                    path="/v1/agent/sessions",
                    description="Сессии тенанта за период: id, время, каналы, preview и курсор",
                ),
            ]
        )
    return CapabilitiesResponse(
        api_version=API_VERSION,
        schema_versions={"bundle": BUNDLE_SCHEMA_VERSION, "trace": 1, "audit": 1},
        scopes=list(ALLOWED_SCOPES),
        tools=tools,
        limits={
            "bundle_bytes": BUNDLE_MAX_BYTES,
            "resolve_candidates": RESOLVE_CANDIDATE_LIMIT,
            "sessions_default_limit": SESSION_LIST_DEFAULT_LIMIT,
            "sessions_max_limit": SESSION_LIST_MAX_LIMIT,
        },
        playbook={"path": "docs/agents/quality-incident.md", "version": PLAYBOOK_VERSION},
        mcp={"enabled": False},
        tenant=_tenant_ref(tenant),
        grant=_grant_info(grant),
    )


@router.get("/sessions", response_model=AgentSessionsResponse)
def list_agent_sessions(
    request: Request,
    response: Response,
    from_value: str = Query(..., alias="from", max_length=64),
    to_value: str = Query(..., alias="to", max_length=64),
    channel: str | None = Query(default=None, max_length=20),
    limit: int = Query(
        default=SESSION_LIST_DEFAULT_LIMIT,
        ge=1,
        le=SESSION_LIST_MAX_LIMIT,
    ),
    cursor: str | None = Query(default=None, max_length=160),
) -> AgentSessionsResponse:
    grant = agent_grant_from_request(request)
    require_agent_scope(grant, "quality:read")
    _reject_object_scoped_list(grant)
    effective_channel = _session_channel(grant, channel)
    since, until = _parse_period(from_value, to_value)
    before = _validate_cursor(cursor)
    tenant = _tenant(grant)
    items, next_cursor = get_dialogue_store().list_sessions(
        tenant_id=tenant.id,
        limit=limit,
        before=before,
        channel=effective_channel,
        updated_from=since,
        updated_to=until,
    )
    response.headers["Cache-Control"] = "no-store"
    return AgentSessionsResponse(
        tenant=_tenant_ref(tenant),
        from_at=since,
        to=until,
        channel=effective_channel,
        limit=limit,
        items=[
            AgentSessionSummary(
                session_id=item.session_id,
                created_at=item.created_at,
                updated_at=item.updated_at,
                channels=list(item.channels),
                last_channel=item.last_channel,
                message_count=item.message_count,
                preview=item.preview,
            )
            for item in items
        ],
        next_cursor=next_cursor,
        has_more=next_cursor is not None,
    )


@router.post("/resolve", response_model=ResolveResponse)
def resolve_quality_link(
    payload: ResolveRequest,
    request: Request,
    response: Response,
) -> ResolveResponse:
    grant = agent_grant_from_request(request)
    require_agent_scope(grant, "quality:read")
    try:
        target = parse_quality_link(
            url=payload.url,
            session_id=payload.session_id,
            message_id=payload.message_id,
        )
    except QualityError as exc:
        raise _quality_error(exc) from exc

    if target.message_id is None and grant.constraints.get("message_id"):
        target = QualityTarget(
            session_id=target.session_id,
            message_id=int(grant.constraints["message_id"]),
        )
    object_ids: list[str | int] = [target.session_id]
    if target.message_id is not None:
        object_ids.append(target.message_id)
    request.state.agent_object_ids = object_ids

    tenant = _tenant(grant)
    try:
        require_agent_object(
            grant,
            session_id=target.session_id,
            message_id=target.message_id,
            keys=("session_id", "message_id"),
        )
        dialogue = _load_dialogue(tenant.id, target.session_id)
    except QualityError as exc:
        raise _quality_error(exc) from exc

    trace_ids = _trace_ids(tenant, target.session_id)
    latest_channel = grant.constraints.get("channel")
    latest = next(
        (
            message.id
            for message in reversed(dialogue.messages)
            if message.role == "assistant"
            and (not latest_channel or message.channel == latest_channel)
        ),
        None,
    )
    response.headers["Cache-Control"] = "no-store"

    if target.message_id is None:
        candidates = assistant_candidates(
            dialogue,
            trace_ids,
            channel=grant.constraints.get("channel"),
            limit=RESOLVE_CANDIDATE_LIMIT,
        )
        # Incident-scoped grants are not valid for a generic answer lookup.
        require_agent_object(grant, incident_id=None, keys=("incident_id",))
        return ResolveResponse(
            tenant=_tenant_ref(tenant),
            session_id=target.session_id,
            message_id=None,
            message_role=None,
            message_created_at=None,
            trace_available=None,
            bundle_url=None,
            selection="session_candidates",
            latest_assistant_message_id=candidates[0]["message_id"] if candidates else latest,
            assistant_messages=[AssistantMessageCandidate(**item) for item in candidates],
        )

    try:
        message = find_message(dialogue, target.message_id)
    except QualityError as exc:
        raise _quality_error(exc) from exc
    if message.role != "assistant":
        raise AgentApiError(
            status_code=404,
            code="MESSAGE_NOT_ASSISTANT",
            message="Bundle доступен только для ответа ассистента",
            details={"session_id": target.session_id, "message_id": target.message_id},
            hint="Передайте id сообщения с ролью assistant",
        )
    require_agent_object(
        grant,
        session_id=target.session_id,
        message_id=target.message_id,
        channel=message.channel,
        incident_id=None,
        keys=("channel", "incident_id"),
    )
    trace_available = target.message_id in trace_ids
    return ResolveResponse(
        tenant=_tenant_ref(tenant),
        session_id=target.session_id,
        message_id=message.id,
        message_role=message.role,
        message_created_at=message.created_at,
        trace_available=trace_available,
        bundle_url=_bundle_url(target.session_id, message.id) if trace_available else None,
        selection="message",
        latest_assistant_message_id=latest,
    )


@router.get("/answers/{session_id}/{message_id}/bundle")
def get_quality_bundle(
    session_id: str,
    message_id: int,
    request: Request,
    response: Response,
) -> dict[str, Any]:
    grant = agent_grant_from_request(request)
    require_agent_scope(grant, "quality:read")
    request.state.agent_object_ids = [session_id, message_id]
    try:
        require_agent_object(
            grant,
            session_id=session_id,
            message_id=message_id,
            keys=("session_id", "message_id"),
        )
        tenant = _tenant(grant)
        dialogue = _load_dialogue(tenant.id, session_id)
        message = find_message(dialogue, message_id)
        if message.role != "assistant":
            raise QualityError(
                "MESSAGE_NOT_ASSISTANT",
                "Bundle доступен только для ответа ассистента",
                details={"session_id": session_id, "message_id": message_id},
                hint="Передайте id сообщения с ролью assistant",
            )
        require_agent_object(
            grant,
            session_id=session_id,
            message_id=message_id,
            channel=message.channel,
            incident_id=None,
            keys=("channel", "incident_id"),
        )
        loaded = _load_trace(tenant, session_id, message_id)
        if loaded is None:
            raise QualityError(
                "TRACE_NOT_AVAILABLE",
                "Для этого сообщения нет сохранённого трейса",
                details={
                    "session_id": session_id,
                    "message_id": message_id,
                    "message_exists": True,
                    "message_role": message.role,
                    "message_created_at": message.created_at,
                    "trace_available": False,
                },
                hint="Ответ мог быть создан до включения трассировки или файл удалён по retention",
            )
        trace, trace_sha256, storage_ref = loaded
        bundle = build_bundle(
            tenant=tenant,
            dialogue=dialogue,
            message=message,
            trace=trace,
            trace_sha256=trace_sha256,
            storage_ref=storage_ref,
        )
    except QualityError as exc:
        raise _quality_error(exc) from exc
    response.headers["Cache-Control"] = "no-store"
    return bundle
