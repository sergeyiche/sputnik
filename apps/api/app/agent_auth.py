"""Bearer-token authentication and access journal for the agent API."""

from __future__ import annotations

from collections.abc import Iterable

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

from apps.api.app.agent_errors import AgentApiError
from apps.api.app.deps import get_agent_grant_store, get_platform_store
from packages.platform.context import scope_var, tenant_var
from packages.platform.host import RequestScope
from packages.security.agent_grants import (
    AgentGrant,
    GrantRevokedError,
    TokenExpiredError,
    TokenInvalidError,
)

_EXEMPT_PATHS = frozenset({"/v1/agent/grants/exchange"})


def _is_agent_path(path: str) -> bool:
    return path == "/v1/agent" or path.startswith("/v1/agent/")


def _bearer_token(request: Request) -> str | None:
    header = request.headers.get("authorization", "").strip()
    scheme, _, value = header.partition(" ")
    if scheme.lower() != "bearer" or not value.strip():
        return None
    return value.strip()


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else ""


def _event_actor(grant: AgentGrant | None) -> tuple[str, str]:
    if grant is None:
        return "unknown", ""
    return "agent", grant.id


def agent_grant_from_request(request: Request) -> AgentGrant:
    grant = getattr(request.state, "agent_grant", None)
    if grant is None:
        raise _auth_error(
            code="TOKEN_MISSING",
            message="Нужен заголовок Authorization: Bearer <token>",
            hint="Получите токен через /v1/agent/grants/exchange",
        )
    return grant


def require_agent_scope(grant: AgentGrant, scope: str) -> AgentGrant:
    if not grant.has_scope(scope):
        raise AgentApiError(
            status_code=403,
            code="SCOPE_DENIED",
            message=f"Токен не имеет права {scope}",
            details={"required_scope": scope, "grant_scopes": list(grant.scopes)},
            hint="Запросите grant с нужным scope у администратора тенанта",
        )
    return grant


def require_agent_object(
    grant: AgentGrant,
    *,
    session_id: str | None = None,
    message_id: int | None = None,
    incident_id: str | None = None,
    channel: str | None = None,
    keys: Iterable[str] | None = None,
) -> None:
    """Enforce optional object constraints on a specific-answer endpoint.

    Routes can verify fields in stages: first session/message, then the channel
    discovered from the transcript.  Every constrained field must eventually be
    passed to a check; a value of ``None`` means "not allowed" for that field.
    A mismatch is a 404: it must not reveal whether the object exists for
    another tenant or outside the grant.
    """
    values = {
        "session_id": session_id,
        "message_id": message_id,
        "incident_id": incident_id,
        "channel": channel,
    }
    selected = set(values) if keys is None else set(keys)
    unknown = selected - set(values)
    if unknown:
        raise ValueError("Неизвестные ограничения: " + ", ".join(sorted(unknown)))
    for key in selected:
        constrained = grant.constraints.get(key)
        if constrained is not None and constrained != values[key]:
            raise AgentApiError(
                status_code=404,
                code="OBJECT_NOT_ALLOWED",
                message="Объект вне выданного доступа",
                details={"constraint": key},
                hint="Проверьте ограничения grant или запросите новый доступ",
            )


def _auth_error(
    *,
    code: str,
    message: str,
    hint: str = "",
    status_code: int = 401,
) -> AgentApiError:
    return AgentApiError(
        status_code=status_code,
        code=code,
        message=message,
        hint=hint,
    )


class AgentAuthMiddleware(BaseHTTPMiddleware):
    """Authenticate ``/v1/agent/*`` calls and append an access event.

    The exchange endpoint is deliberately exempt: it authenticates by the
    one-time claim code and records its own event.  For other agent routes the
    tenant comes from the token, not from the Host header.
    """

    async def dispatch(self, request: Request, call_next) -> Response:
        path = request.url.path
        if not _is_agent_path(path) or path.rstrip("/") in _EXEMPT_PATHS:
            return await call_next(request)

        store = get_agent_grant_store()
        token = _bearer_token(request)
        if token is None:
            error = _auth_error(
                code="TOKEN_MISSING",
                message="Нужен заголовок Authorization: Bearer <token>",
                hint="Получите токен через /v1/agent/grants/exchange",
            )
            self._record(request, None, "api_call", error.status_code)
            return error.response()

        try:
            grant = store.resolve_token(token)
        except TokenExpiredError:
            error = _auth_error(
                code="TOKEN_EXPIRED",
                message="Срок действия токена истёк",
                hint="Получите новый grant у администратора тенанта",
            )
            self._record(request, None, "api_call", error.status_code)
            return error.response()
        except GrantRevokedError:
            error = _auth_error(
                code="GRANT_REVOKED",
                message="Доступ отозван",
                hint="Получите новый grant у администратора тенанта",
            )
            self._record(request, None, "api_call", error.status_code)
            return error.response()
        except TokenInvalidError:
            error = _auth_error(
                code="TOKEN_INVALID",
                message="Токен недействителен",
                hint="Получите токен через /v1/agent/grants/exchange",
            )
            self._record(request, None, "api_call", error.status_code)
            return error.response()

        tenant = get_platform_store().get_by_id(grant.tenant_id)
        if tenant is None or tenant.status != "active":
            error = _auth_error(
                code="TENANT_NOT_ACTIVE",
                message="Организация недоступна для агентского доступа",
                hint="Проверьте статус организации",
                status_code=403,
            )
            self._record(request, grant, "api_call", error.status_code)
            return error.response()

        request.state.agent_grant = grant
        request.state.agent_object_ids = []
        previous_scope = scope_var.get()
        scope_token = scope_var.set(
            RequestScope(kind="tenant", host=previous_scope.host, slug=tenant.slug)
        )
        tenant_token = tenant_var.set(tenant)
        status_code = 500
        try:
            response = await call_next(request)
            status_code = response.status_code
            return response
        finally:
            tenant_var.reset(tenant_token)
            scope_var.reset(scope_token)
            self._record(request, grant, "api_call", status_code)

    @staticmethod
    def _record(request: Request, grant: AgentGrant | None, action: str, status_code: int) -> None:
        actor_type, actor_id = _event_actor(grant)
        try:
            get_agent_grant_store().record_event(
                tenant_id=grant.tenant_id if grant is not None else None,
                grant_id=grant.id if grant is not None else None,
                actor_type=actor_type,
                actor_id=actor_id,
                action=action,
                method=request.method,
                path=request.url.path,
                status_code=status_code,
                object_ids=getattr(request.state, "agent_object_ids", ()),
                ip=_client_ip(request),
                user_agent=request.headers.get("user-agent", ""),
            )
        except Exception:
            # A journal failure must not leak data or change the response.
            import logging

            logging.getLogger("uvicorn.error").exception("Не удалось записать agent access event")
