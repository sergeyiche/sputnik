"""Read-only agent API: capabilities, link resolution and Evidence Bundle."""

from __future__ import annotations

import hashlib
from typing import Any, Literal
from urllib.parse import quote

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, Field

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
API_VERSION = "2026-12-17"
RESOLVE_CANDIDATE_LIMIT = 20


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
        },
        playbook={"path": "docs/agents/quality-incident.md", "version": "1"},
        mcp={"enabled": False},
        tenant=_tenant_ref(tenant),
        grant=_grant_info(grant),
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
