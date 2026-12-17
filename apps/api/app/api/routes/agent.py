"""Tenant-issued grants for agent access and the one-time claim exchange."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field, field_validator, model_validator

from apps.api.app.agent_errors import AgentApiError
from apps.api.app.api.routes.admin import require_admin
from apps.api.app.deps import get_agent_grant_store, get_platform_store
from packages.platform.context import tenant_var
from packages.security.agent_grants import (
    AgentGrant,
    AgentGrantError,
    ClaimExpiredError,
    ClaimUsedError,
    GrantRevokedError,
    InvalidClaimError,
    InvalidConstraintsError,
    InvalidScopeError,
)

Scope = Literal["quality:read", "quality:propose", "quality:evaluate"]

admin_router = APIRouter(prefix="/v1/admin/agent-grants", tags=["agent-grants"])
agent_router = APIRouter(prefix="/v1/agent", tags=["agent"])


class AgentGrantConstraints(BaseModel):
    session_id: str | None = Field(default=None, min_length=1, max_length=128)
    message_id: int | None = Field(default=None, ge=1)
    incident_id: str | None = Field(default=None, min_length=1, max_length=128)
    channel: str | None = Field(default=None, min_length=1, max_length=128)

    @model_validator(mode="after")
    def _message_needs_session(self) -> "AgentGrantConstraints":
        if self.message_id is not None and not self.session_id:
            raise ValueError("Ограничение message_id требует session_id")
        return self


class AgentGrantCreateRequest(BaseModel):
    reason: str = Field(..., min_length=1, max_length=500)
    scopes: list[Scope] = Field(..., min_length=1)
    constraints: AgentGrantConstraints = Field(default_factory=AgentGrantConstraints)

    @field_validator("reason")
    @classmethod
    def _reason_not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Укажите причину выдачи доступа")
        return value


class AgentGrantView(BaseModel):
    id: str
    tenant_id: int
    issued_by: str
    reason: str
    scopes: list[str]
    constraints: dict[str, Any]
    status: Literal["pending_claim", "active", "expired", "revoked"]
    claim_expires_at: datetime
    token_expires_at: datetime | None
    claim_used_at: datetime | None
    revoked_at: datetime | None
    created_at: datetime


class AgentGrantIssuedView(AgentGrantView):
    claim_code: str
    claim_ttl_minutes: int
    token_ttl_minutes: int


class AgentGrantListResponse(BaseModel):
    items: list[AgentGrantView]


class AgentGrantExchangeRequest(BaseModel):
    claim_code: str = Field(..., min_length=1, max_length=256)


class AgentGrantExchangeResponse(BaseModel):
    access_token: str
    token_type: Literal["Bearer"] = "Bearer"
    expires_at: datetime
    grant_id: str
    scopes: list[str]
    constraints: dict[str, Any]
    tenant: dict[str, Any]


def _admin_tenant():
    tenant = tenant_var.get()
    if tenant is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Откройте кабинет организации")
    return tenant


def _view(grant: AgentGrant) -> AgentGrantView:
    return AgentGrantView(
        id=grant.id,
        tenant_id=grant.tenant_id,
        issued_by=grant.issued_by,
        reason=grant.reason,
        scopes=list(grant.scopes),
        constraints=grant.constraints,
        status=grant.status_at(),
        claim_expires_at=grant.claim_expires_at,
        token_expires_at=grant.token_expires_at,
        claim_used_at=grant.claim_used_at,
        revoked_at=grant.revoked_at,
        created_at=grant.created_at,
    )


def _record_admin_event(
    request: Request,
    *,
    tenant_id: int,
    grant_id: str | None,
    actor_id: str,
    action: str,
    status_code: int,
) -> None:
    try:
        get_agent_grant_store().record_event(
            tenant_id=tenant_id,
            grant_id=grant_id,
            actor_type="admin",
            actor_id=actor_id,
            action=action,
            method=request.method,
            path=request.url.path,
            status_code=status_code,
            ip=request.client.host if request.client else "",
            user_agent=request.headers.get("user-agent", ""),
        )
    except Exception:
        import logging

        logging.getLogger("uvicorn.error").exception("Не удалось записать agent admin event")


def _exchange_error(
    request: Request,
    *,
    status_code: int,
    code: str,
    message: str,
    hint: str = "",
) -> AgentApiError:
    try:
        get_agent_grant_store().record_event(
            tenant_id=None,
            grant_id=None,
            actor_type="unknown",
            actor_id="",
            action="claim_exchange",
            method=request.method,
            path=request.url.path,
            status_code=status_code,
            ip=request.client.host if request.client else "",
            user_agent=request.headers.get("user-agent", ""),
        )
    except Exception:
        import logging

        logging.getLogger("uvicorn.error").exception("Не удалось записать claim exchange event")
    return AgentApiError(
        status_code=status_code,
        code=code,
        message=message,
        hint=hint,
    )


@admin_router.post("", response_model=AgentGrantIssuedView, status_code=status.HTTP_201_CREATED)
def create_agent_grant(
    payload: AgentGrantCreateRequest,
    request: Request,
    response: Response,
    _: None = Depends(require_admin),
) -> AgentGrantIssuedView:
    tenant = _admin_tenant()
    store = get_agent_grant_store()
    with_constraints = payload.constraints.model_dump(exclude_none=True)
    try:
        issued = store.create_grant(
            tenant_id=tenant.id,
            issued_by=tenant.email or "tenant-admin",
            reason=payload.reason,
            scopes=payload.scopes,
            constraints=with_constraints,
        )
    except (InvalidScopeError, InvalidConstraintsError, AgentGrantError) as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    response.headers["Cache-Control"] = "no-store"
    _record_admin_event(
        request,
        tenant_id=tenant.id,
        grant_id=issued.grant.id,
        actor_id=tenant.email or "tenant-admin",
        action="grant_create",
        status_code=status.HTTP_201_CREATED,
    )
    return AgentGrantIssuedView(
        **_view(issued.grant).model_dump(exclude={"status"}),
        status=issued.grant.status_at(),
        claim_code=issued.claim_code,
        claim_ttl_minutes=5,
        token_ttl_minutes=60,
    )


@admin_router.get("", response_model=AgentGrantListResponse)
def list_agent_grants(
    _: None = Depends(require_admin),
) -> AgentGrantListResponse:
    tenant = _admin_tenant()
    grants = get_agent_grant_store().list_grants(tenant.id)
    return AgentGrantListResponse(items=[_view(grant) for grant in grants])


@admin_router.delete("/{grant_id}", status_code=status.HTTP_204_NO_CONTENT)
def revoke_agent_grant(
    grant_id: str,
    request: Request,
    _: None = Depends(require_admin),
) -> Response:
    tenant = _admin_tenant()
    if not get_agent_grant_store().revoke_grant(tenant.id, grant_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Доступ не найден")
    _record_admin_event(
        request,
        tenant_id=tenant.id,
        grant_id=grant_id,
        actor_id=tenant.email or "tenant-admin",
        action="grant_revoke",
        status_code=status.HTTP_204_NO_CONTENT,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@agent_router.post("/grants/exchange", response_model=AgentGrantExchangeResponse)
def exchange_agent_grant(
    payload: AgentGrantExchangeRequest,
    request: Request,
    response: Response,
) -> AgentGrantExchangeResponse:
    store = get_agent_grant_store()
    try:
        exchanged = store.exchange_claim(payload.claim_code)
    except ClaimExpiredError:
        raise _exchange_error(
            request,
            status_code=status.HTTP_401_UNAUTHORIZED,
            code="CLAIM_EXPIRED",
            message="Срок действия claim-кода истёк",
            hint="Запросите новый grant у администратора тенанта",
        )
    except ClaimUsedError:
        raise _exchange_error(
            request,
            status_code=status.HTTP_409_CONFLICT,
            code="CLAIM_USED",
            message="Claim-код уже использован",
            hint="Используйте полученный токен или запросите новый grant",
        )
    except GrantRevokedError:
        raise _exchange_error(
            request,
            status_code=status.HTTP_401_UNAUTHORIZED,
            code="GRANT_REVOKED",
            message="Доступ отозван",
            hint="Запросите новый grant у администратора тенанта",
        )
    except InvalidClaimError:
        raise _exchange_error(
            request,
            status_code=status.HTTP_401_UNAUTHORIZED,
            code="CLAIM_INVALID",
            message="Claim-код недействителен",
            hint="Проверьте код и скопируйте его без пробелов",
        )

    tenant = get_platform_store().get_by_id(exchanged.grant.tenant_id)
    if tenant is None or tenant.status != "active":
        raise _exchange_error(
            request,
            status_code=status.HTTP_403_FORBIDDEN,
            code="TENANT_NOT_ACTIVE",
            message="Организация недоступна для агентского доступа",
            hint="Проверьте статус организации",
        )
    try:
        store.record_event(
            tenant_id=tenant.id,
            grant_id=exchanged.grant.id,
            actor_type="agent",
            actor_id=exchanged.grant.id,
            action="claim_exchange",
            method=request.method,
            path=request.url.path,
            status_code=status.HTTP_200_OK,
            ip=request.client.host if request.client else "",
            user_agent=request.headers.get("user-agent", ""),
        )
    except Exception:
        import logging

        logging.getLogger("uvicorn.error").exception("Не удалось записать claim exchange event")
    response.headers["Cache-Control"] = "no-store"
    assert exchanged.grant.token_expires_at is not None
    return AgentGrantExchangeResponse(
        access_token=exchanged.access_token,
        expires_at=exchanged.grant.token_expires_at,
        grant_id=exchanged.grant.id,
        scopes=list(exchanged.grant.scopes),
        constraints=exchanged.grant.constraints,
        tenant={"id": tenant.id, "slug": tenant.slug},
    )
