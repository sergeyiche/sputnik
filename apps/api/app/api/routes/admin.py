"""Admin API: knowledge base files, conversion, full import and the system prompt."""

from __future__ import annotations

import ipaddress
import logging
import time
from datetime import datetime
from urllib.parse import quote

from fastapi import APIRouter, Cookie, Depends, File, Form, HTTPException, Query, Request, Response, UploadFile, status
from pydantic import BaseModel, Field

from apps.api.app.config import settings
from apps.api.app.deps import (
    get_admin_auth,
    get_care_store,
    get_dialogue_store,
    get_ingest_runner,
    get_knowledge_files_service,
    get_mailer,
    get_platform_store,
    get_skill_router,
    get_sticky_skills,
    get_system_prompt_store,
    get_vector_store,
    invalidate_skill_router,
)
from apps.api.app.tenant_sessions import drop as drop_tenant_session
from apps.api.app.tenant_sessions import drop_for_tenant
from apps.api.app.tenant_sessions import issue as issue_tenant_session
from apps.api.app.tenant_sessions import tenant_id_for
from packages.integrations.mailtrap import MailtrapError, MailtrapMailer
from packages.integrations.mailtrap.emails import password_reset_html, password_reset_text
from packages.dialogue.store import DialogueStore
from packages.platform.context import scope_var, tenant_var
from packages.platform.emails import valid_email
from packages.platform.store import MAX_STARTER_QUESTION, PlatformError, PlatformStore, Tenant, TenantNotFoundError
from packages.admin.ingest_jobs import IngestAlreadyRunningError, IngestJobRunner
from packages.admin.knowledge_files import (
    DocumentContent,
    FileExistsConflictError,
    FileMissingError,
    FileTooLargeError,
    InvalidFileError,
    KnowledgeFilesService,
)
from packages.admin.prompt_store import (
    PromptSnapshot,
    PromptUnchangedError,
    PromptValidationError,
    PromptVersionNotFoundError,
    SystemPromptStore,
)
from packages.rag.prompts import reload_system_prompt
from packages.rag.trace_cache import (
    TraceCacheError,
    available_ids as trace_available_ids,
    enabled as trace_cache_enabled,
    get as get_cached_trace,
    info as trace_file_info,
)
from packages.etl.convert import ConvertResult
from packages.etl.converters import SUPPORTED_EXTENSIONS
from packages.knowledge.base import VectorStore
from packages.security.admin_auth import (
    AdminAuthNotConfiguredError,
    AdminAuthService,
    TooManyAttemptsError,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/v1/admin", tags=["admin"])

COOKIE_PATH = "/v1/admin"
_RESET_WINDOW_SECONDS = 15 * 60
_RESET_LIMIT = 5
_reset_attempts: dict[str, list[float]] = {}


def _forgot_detail() -> str:
    minutes = settings.password_reset_ttl_minutes
    return (
        "Если эта почта привязана к кабинету, мы отправили письмо со ссылкой. "
        f"Она действует {minutes} мин."
    )


# --- auth ------------------------------------------------------------------------------


def _client_id(request: Request) -> str:
    """Client IP for login throttling; trusts X-Real-IP only from private proxies (nginx)."""
    host = request.client.host if request.client else "unknown"
    forwarded = request.headers.get("x-real-ip", "").strip()
    try:
        if forwarded and ipaddress.ip_address(host).is_private:
            return forwarded
    except ValueError:
        pass
    return host


def require_admin(
    auth: AdminAuthService = Depends(get_admin_auth),
    token: str | None = Cookie(default=None, alias=settings.admin_cookie_name),
) -> None:
    scope = scope_var.get()
    if scope.kind == "tenant":
        tenant = tenant_var.get()
        if tenant is None or tenant.status not in {"pending", "active", "suspended"}:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Организация не найдена или отклонена")
        if tenant_id_for(token) != tenant.id:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Требуется вход")
        return
    if not auth.configured:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Админка не настроена: задайте ADMIN_USERNAME и ADMIN_PASSWORD")
    if not auth.validate(token):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Требуется вход")


class LoginRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=200)
    password: str = Field(..., min_length=1, max_length=256)


class MeResponse(BaseModel):
    username: str


@router.post("/login", response_model=MeResponse)
def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    auth: AdminAuthService = Depends(get_admin_auth),
) -> MeResponse:
    if scope_var.get().kind == "tenant":
        return _login_tenant(payload, response)

    client = _client_id(request)
    try:
        token = auth.login(payload.username, payload.password, client)
    except AdminAuthNotConfiguredError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from exc
    except TooManyAttemptsError as exc:
        logger.warning("Admin login throttled for %s", client)
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS, str(exc), headers={"Retry-After": str(exc.retry_after)}
        ) from exc

    if token is None:
        logger.warning("Admin login failed for %s (user=%r)", client, payload.username)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Неверный логин или пароль")

    response.set_cookie(
        key=settings.admin_cookie_name,
        value=token,
        max_age=auth.session_ttl_seconds,
        httponly=True,
        secure=settings.admin_cookie_secure,
        samesite="strict",
        path=COOKIE_PATH,
    )
    logger.info("Admin logged in from %s", client)
    return MeResponse(username=payload.username)


def _login_tenant(payload: LoginRequest, response: Response) -> MeResponse:
    tenant = tenant_var.get()
    if tenant is None or tenant.status not in {"pending", "active", "suspended"}:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Организация не найдена или отклонена")
    owner = get_platform_store().authenticate(payload.username, payload.password)
    if owner is None or owner.id != tenant.id:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Неверный логин или пароль")
    token = issue_tenant_session(tenant.id, settings.admin_session_ttl_minutes * 60)
    response.set_cookie(
        key=settings.admin_cookie_name,
        value=token,
        max_age=settings.admin_session_ttl_minutes * 60,
        httponly=True,
        secure=settings.admin_cookie_secure,
        samesite="strict",
        path=COOKIE_PATH,
    )
    return MeResponse(username=payload.username)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(
    response: Response,
    auth: AdminAuthService = Depends(get_admin_auth),
    token: str | None = Cookie(default=None, alias=settings.admin_cookie_name),
) -> Response:
    auth.logout(token)
    drop_tenant_session(token)
    response.delete_cookie(settings.admin_cookie_name, path=COOKIE_PATH)
    response.status_code = status.HTTP_204_NO_CONTENT
    return response


@router.get("/me", response_model=MeResponse, dependencies=[Depends(require_admin)])
def me(token: str | None = Cookie(default=None, alias=settings.admin_cookie_name)) -> MeResponse:
    tenant = tenant_var.get()
    if scope_var.get().kind == "tenant" and tenant is not None:
        return MeResponse(username=tenant.email)
    return MeResponse(username=settings.admin_username)


class ForgotPasswordRequest(BaseModel):
    email: str = Field(..., min_length=3, max_length=200)


class ResetPasswordRequest(BaseModel):
    token: str = Field(..., min_length=10, max_length=512)
    password: str = Field(..., min_length=8, max_length=256)


class MessageResponse(BaseModel):
    detail: str


def clear_password_reset_throttle() -> None:
    _reset_attempts.clear()


def _throttle_password_reset(client: str, email: str) -> None:
    key = f"{client}|{email.strip().lower()}"
    now = time.monotonic()
    hits = [stamp for stamp in _reset_attempts.get(key, []) if now - stamp < _RESET_WINDOW_SECONDS]
    if len(hits) >= _RESET_LIMIT:
        _reset_attempts[key] = hits
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "Слишком много запросов. Попробуйте позже.",
            headers={"Retry-After": "900"},
        )
    hits.append(now)
    _reset_attempts[key] = hits


def _owner_tenant() -> Tenant:
    tenant = tenant_var.get()
    if scope_var.get().kind != "tenant" or tenant is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Восстановление пароля доступно в кабинете организации")
    return tenant


def _reset_link(request: Request, slug: str, token: str) -> str:
    base = settings.platform_base_domain.strip().lower().strip(".")
    raw = request.headers.get("host", "").split(",")[0].strip().lower()
    hostname, separator, port = raw.partition(":")
    allowed = {f"{slug}.{base}"}
    if hostname.endswith(".localhost"):
        allowed.add(hostname)
    if hostname not in allowed:
        hostname = f"{slug}.{base}"
        separator = ""
        port = ""
    forwarded = request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
    scheme = forwarded if forwarded in {"http", "https"} else request.url.scheme
    if scheme not in {"http", "https"}:
        scheme = "https"
    host = f"{hostname}:{port}" if separator and port else hostname
    return f"{scheme}://{host}/admin/#reset={quote(token, safe='')}"


@router.post("/password/forgot", response_model=MessageResponse)
def forgot_password(
    payload: ForgotPasswordRequest,
    request: Request,
    store: PlatformStore = Depends(get_platform_store),
    mailer: MailtrapMailer = Depends(get_mailer),
) -> MessageResponse:
    tenant = _owner_tenant()
    email = payload.email.strip().lower()
    if not valid_email(email):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Укажите корректный email")
    _throttle_password_reset(_client_id(request), email)
    if not mailer.configured:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Отправка писем не настроена")
    issued = store.issue_password_reset(
        email,
        tenant_id=tenant.id,
        ttl_seconds=settings.password_reset_ttl_minutes * 60,
    )
    if issued is None:
        return MessageResponse(detail=_forgot_detail())
    minutes = settings.password_reset_ttl_minutes
    link = _reset_link(request, tenant.slug, issued.token)
    text = password_reset_text(minutes=minutes, reset_url=link)
    html = password_reset_html(minutes=minutes, reset_url=link)
    try:
        mailer.send(
            to_email=issued.email,
            subject="Восстановление пароля кабинета Спутник",
            text=text,
            html=html,
        )
    except MailtrapError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc
    return MessageResponse(detail=_forgot_detail())


@router.post("/password/reset", response_model=MessageResponse)
def reset_password(
    payload: ResetPasswordRequest,
    store: PlatformStore = Depends(get_platform_store),
) -> MessageResponse:
    try:
        tenant = store.reset_password(payload.token, payload.password)
    except PlatformError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    drop_for_tenant(tenant.id)
    return MessageResponse(detail="Пароль обновлён. Войдите с новым паролем.")


# --- sources (knowledge_sources) -------------------------------------------------------


class SourceItem(BaseModel):
    name: str
    title: str
    format: str
    size_bytes: int
    modified_at: datetime
    supported: bool
    conversion_status: str
    document: str | None


class SourcesResponse(BaseModel):
    items: list[SourceItem]
    supported_formats: list[str]
    max_upload_mb: int


class ConvertRequest(BaseModel):
    name: str | None = Field(default=None, description="Файл в knowledge_sources; пусто — все новые и изменённые")


class ConvertResultItem(BaseModel):
    source: str
    document: str
    status: str
    message: str = ""


class ConvertResponse(BaseModel):
    results: list[ConvertResultItem]


class DeleteResponse(BaseModel):
    deleted: list[str]


def _convert_item(result: ConvertResult) -> ConvertResultItem:
    return ConvertResultItem(
        source=result.source.name,
        document=result.output.name,
        status=result.status,
        message=result.message,
    )


def _file_error(exc: Exception) -> HTTPException:
    if isinstance(exc, FileMissingError):
        return HTTPException(status.HTTP_404_NOT_FOUND, str(exc))
    if isinstance(exc, FileExistsConflictError):
        return HTTPException(status.HTTP_409_CONFLICT, str(exc))
    if isinstance(exc, FileTooLargeError):
        return HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, str(exc))
    return HTTPException(status.HTTP_400_BAD_REQUEST, str(exc))


@router.get("/sources", response_model=SourcesResponse, dependencies=[Depends(require_admin)])
def list_sources(service: KnowledgeFilesService = Depends(get_knowledge_files_service)) -> SourcesResponse:
    return SourcesResponse(
        items=[SourceItem(**vars(item)) for item in service.list_sources()],
        supported_formats=sorted(ext.lstrip(".") for ext in SUPPORTED_EXTENSIONS),
        max_upload_mb=service.max_upload_bytes // (1024 * 1024),
    )


@router.post(
    "/sources",
    response_model=SourceItem,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_admin)],
)
def upload_source(
    file: UploadFile = File(...),
    overwrite: bool = Form(False),
    service: KnowledgeFilesService = Depends(get_knowledge_files_service),
) -> SourceItem:
    try:
        item = service.save_upload(file.filename or "", file.file, overwrite=overwrite)
    except (InvalidFileError, FileExistsConflictError, FileTooLargeError) as exc:
        raise _file_error(exc) from exc
    finally:
        file.file.close()
    return SourceItem(**vars(item))


@router.delete("/sources", response_model=DeleteResponse, dependencies=[Depends(require_admin)])
def delete_source(
    name: str = Query(..., min_length=1),
    service: KnowledgeFilesService = Depends(get_knowledge_files_service),
) -> DeleteResponse:
    try:
        return DeleteResponse(deleted=service.delete_source(name))
    except (InvalidFileError, FileMissingError) as exc:
        raise _file_error(exc) from exc


@router.post("/convert", response_model=ConvertResponse, dependencies=[Depends(require_admin)])
def convert(
    payload: ConvertRequest,
    service: KnowledgeFilesService = Depends(get_knowledge_files_service),
) -> ConvertResponse:
    try:
        results = [service.convert_source(payload.name)] if payload.name else service.convert_pending()
    except (InvalidFileError, FileMissingError) as exc:
        raise _file_error(exc) from exc
    return ConvertResponse(results=[_convert_item(r) for r in results])


# --- documents (knowledge) and import --------------------------------------------------


class DocumentItem(BaseModel):
    name: str
    size_bytes: int
    modified_at: datetime
    converted_at: datetime | None
    source_file: str | None
    in_index: bool


class DocumentsResponse(BaseModel):
    items: list[DocumentItem]
    chunk_count: int


class DocumentContentResponse(BaseModel):
    name: str
    content: str
    size_bytes: int
    modified_at: datetime
    converted_at: datetime | None
    source_file: str | None
    in_index: bool


class SaveDocumentRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=1024)
    content: str


class IngestStateResponse(BaseModel):
    status: str
    phase: str | None
    started_at: datetime | None
    finished_at: datetime | None
    documents: int
    chunks_total: int
    chunks_done: int
    duration_seconds: float | None
    error: str | None


@router.get("/documents", response_model=DocumentsResponse, dependencies=[Depends(require_admin)])
def list_documents(
    service: KnowledgeFilesService = Depends(get_knowledge_files_service),
    store: VectorStore = Depends(get_vector_store),
) -> DocumentsResponse:
    try:
        indexed = set(store.list_documents())
        chunk_count = store.count()
    except Exception:
        logger.exception("Cannot read vector store index")
        indexed, chunk_count = set(), 0
    return DocumentsResponse(
        items=[DocumentItem(**vars(item)) for item in service.list_documents(indexed)],
        chunk_count=chunk_count,
    )


def _document_response(document: DocumentContent, store: VectorStore) -> DocumentContentResponse:
    try:
        in_index = document.name in set(store.list_documents())
    except Exception:
        logger.exception("Cannot read vector store index")
        in_index = False
    return DocumentContentResponse(**vars(document), in_index=in_index)


@router.get(
    "/documents/content",
    response_model=DocumentContentResponse,
    dependencies=[Depends(require_admin)],
)
def read_document(
    response: Response,
    name: str = Query(..., min_length=1, max_length=1024),
    service: KnowledgeFilesService = Depends(get_knowledge_files_service),
    store: VectorStore = Depends(get_vector_store),
) -> DocumentContentResponse:
    try:
        document = service.read_document(name)
    except (InvalidFileError, FileMissingError) as exc:
        raise _file_error(exc) from exc
    response.headers["Cache-Control"] = "no-store"
    return _document_response(document, store)


@router.put(
    "/documents/content",
    response_model=DocumentContentResponse,
    dependencies=[Depends(require_admin)],
)
def save_document(
    payload: SaveDocumentRequest,
    service: KnowledgeFilesService = Depends(get_knowledge_files_service),
    store: VectorStore = Depends(get_vector_store),
) -> DocumentContentResponse:
    try:
        document = service.save_document(payload.name, payload.content)
    except (InvalidFileError, FileMissingError, FileTooLargeError) as exc:
        raise _file_error(exc) from exc
    return _document_response(document, store)


@router.delete("/documents", response_model=DeleteResponse, dependencies=[Depends(require_admin)])
def delete_document(
    name: str = Query(..., min_length=1, max_length=1024),
    service: KnowledgeFilesService = Depends(get_knowledge_files_service),
) -> DeleteResponse:
    try:
        return DeleteResponse(deleted=service.delete_document(name))
    except (InvalidFileError, FileMissingError) as exc:
        raise _file_error(exc) from exc


@router.get("/ingest", response_model=IngestStateResponse, dependencies=[Depends(require_admin)])
def ingest_status(runner: IngestJobRunner = Depends(get_ingest_runner)) -> IngestStateResponse:
    return IngestStateResponse(**runner.state.to_dict())


@router.post(
    "/ingest",
    response_model=IngestStateResponse,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_admin)],
)
def start_ingest(runner: IngestJobRunner = Depends(get_ingest_runner)) -> IngestStateResponse:
    try:
        state = runner.start()
    except IngestAlreadyRunningError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    logger.info("Admin started full import")
    return IngestStateResponse(**state.to_dict())


# --- system prompt ---------------------------------------------------------------------


class PromptVersionItem(BaseModel):
    id: str
    created_at: datetime
    note: str
    content: str
    active: bool


class PromptStateResponse(BaseModel):
    content: str
    mode: str
    active_version_id: str | None
    default_content: str
    versions: list[PromptVersionItem]


class SavePromptRequest(BaseModel):
    content: str = Field(..., min_length=1, max_length=20_000)
    note: str = Field(default="", max_length=200)


class ActivatePromptRequest(BaseModel):
    version_id: str = Field(..., min_length=1, max_length=64)


def _prompt_response(snapshot: PromptSnapshot) -> PromptStateResponse:
    return PromptStateResponse(
        content=snapshot.content,
        mode=snapshot.mode,
        active_version_id=snapshot.active_version_id,
        default_content=snapshot.default_content,
        versions=[
            PromptVersionItem(
                id=item.id,
                created_at=item.created_at,
                note=item.note,
                content=item.content,
                active=item.id == snapshot.active_version_id,
            )
            for item in snapshot.versions
        ],
    )


def _apply_prompt(store: SystemPromptStore, snapshot: PromptSnapshot) -> PromptStateResponse:
    """Publish the new active text to the process that answers chat requests."""
    store.invalidate_cache()
    reload_system_prompt()
    return _prompt_response(snapshot)


@router.get("/prompt", response_model=PromptStateResponse, dependencies=[Depends(require_admin)])
def get_prompt(store: SystemPromptStore = Depends(get_system_prompt_store)) -> PromptStateResponse:
    return _prompt_response(store.snapshot())


@router.put("/prompt", response_model=PromptStateResponse, dependencies=[Depends(require_admin)])
def save_prompt(
    payload: SavePromptRequest,
    store: SystemPromptStore = Depends(get_system_prompt_store),
) -> PromptStateResponse:
    try:
        snapshot = store.save(payload.content, payload.note)
    except PromptUnchangedError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    except PromptValidationError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    return _apply_prompt(store, snapshot)


@router.post("/prompt/activate", response_model=PromptStateResponse, dependencies=[Depends(require_admin)])
def activate_prompt(
    payload: ActivatePromptRequest,
    store: SystemPromptStore = Depends(get_system_prompt_store),
) -> PromptStateResponse:
    try:
        snapshot = store.activate(payload.version_id)
    except PromptVersionNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    return _apply_prompt(store, snapshot)


@router.post("/prompt/restore-default", response_model=PromptStateResponse, dependencies=[Depends(require_admin)])
def restore_default_prompt(store: SystemPromptStore = Depends(get_system_prompt_store)) -> PromptStateResponse:
    return _apply_prompt(store, store.restore_default())


class StarterQuestionBody(BaseModel):
    text: str = Field(..., min_length=1, max_length=MAX_STARTER_QUESTION)


def _question_tenant() -> Tenant:
    tenant = tenant_var.get()
    if tenant is None or tenant.status not in {"pending", "active", "suspended"}:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Организация не найдена или отклонена")
    return tenant


def _question_payload(item) -> dict:
    return {"id": item.id, "text": item.text}


@router.get("/questions", dependencies=[Depends(require_admin)])
def list_questions(store: PlatformStore = Depends(get_platform_store)) -> dict:
    items = store.list_starter_questions(_question_tenant().id)
    return {"items": [_question_payload(item) for item in items]}


@router.post("/questions", dependencies=[Depends(require_admin)])
def add_question(payload: StarterQuestionBody, store: PlatformStore = Depends(get_platform_store)) -> dict:
    try:
        item = store.add_starter_question(_question_tenant().id, payload.text)
    except (PlatformError, TenantNotFoundError) as exc:
        code = status.HTTP_404_NOT_FOUND if isinstance(exc, TenantNotFoundError) else status.HTTP_400_BAD_REQUEST
        raise HTTPException(code, str(exc)) from exc
    return _question_payload(item)


@router.put("/questions/{question_id}", dependencies=[Depends(require_admin)])
def update_question(
    question_id: int,
    payload: StarterQuestionBody,
    store: PlatformStore = Depends(get_platform_store),
) -> dict:
    try:
        item = store.update_starter_question(_question_tenant().id, question_id, payload.text)
    except TenantNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except PlatformError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    return _question_payload(item)


@router.delete("/questions/{question_id}", dependencies=[Depends(require_admin)])
def delete_question(question_id: int, store: PlatformStore = Depends(get_platform_store)) -> Response:
    try:
        store.delete_starter_question(_question_tenant().id, question_id)
    except TenantNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- skills ---------------------------------------------------------------------------


class SkillBody(BaseModel):
    name: str | None = None
    title: str | None = None
    type: str | None = None
    skill_type: str | None = None
    activation: str | None = None
    description: str | None = None
    body: str | None = None
    priority: int | None = None
    sticky_turns: int | None = None
    enabled: bool | None = None
    retrieval_boost: list[str] | None = None
    query_hints: list[str] | None = None
    allowed_tools: list[str] | None = None
    config: dict | None = None
    examples: list[str] | None = None


class SkillPreviewBody(BaseModel):
    question: str = Field(..., min_length=1, max_length=2000)


def _skill_payload(skill) -> dict:
    return {
        "id": skill.id,
        "name": skill.name,
        "title": skill.title,
        "type": skill.type,
        "activation": skill.activation,
        "description": skill.description,
        "body": skill.body,
        "priority": skill.priority,
        "sticky_turns": skill.sticky_turns,
        "enabled": skill.enabled,
        "retrieval_boost": skill.retrieval_boost,
        "query_hints": skill.query_hints,
        "allowed_tools": skill.allowed_tools,
        "config": skill.config,
        "examples": [ex.text for ex in skill.examples],
        "created_at": skill.created_at,
        "updated_at": skill.updated_at,
    }


@router.get("/skills", dependencies=[Depends(require_admin)])
def list_skills(store: PlatformStore = Depends(get_platform_store)) -> dict:
    items = store.list_skills(_question_tenant().id)
    return {"items": [_skill_payload(item) for item in items]}


@router.post("/skills", dependencies=[Depends(require_admin)], status_code=status.HTTP_201_CREATED)
def create_skill(payload: SkillBody, store: PlatformStore = Depends(get_platform_store)) -> dict:
    tenant = _question_tenant()
    try:
        skill = store.create_skill(tenant.id, payload.model_dump(exclude_none=True))
    except TenantNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except PlatformError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    invalidate_skill_router(tenant.id)
    return _skill_payload(skill)


@router.get("/skills/{skill_id}", dependencies=[Depends(require_admin)])
def get_skill(skill_id: int, store: PlatformStore = Depends(get_platform_store)) -> dict:
    try:
        return _skill_payload(store.get_skill(_question_tenant().id, skill_id))
    except TenantNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc


@router.patch("/skills/{skill_id}", dependencies=[Depends(require_admin)])
def update_skill(
    skill_id: int,
    payload: SkillBody,
    store: PlatformStore = Depends(get_platform_store),
) -> dict:
    tenant = _question_tenant()
    try:
        skill = store.update_skill(tenant.id, skill_id, payload.model_dump(exclude_none=True))
    except TenantNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except PlatformError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    invalidate_skill_router(tenant.id)
    return _skill_payload(skill)


@router.delete("/skills/{skill_id}", dependencies=[Depends(require_admin)])
def delete_skill(skill_id: int, store: PlatformStore = Depends(get_platform_store)) -> Response:
    tenant = _question_tenant()
    try:
        store.delete_skill(tenant.id, skill_id)
    except TenantNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    invalidate_skill_router(tenant.id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/skills/seed", dependencies=[Depends(require_admin)])
def seed_skills(store: PlatformStore = Depends(get_platform_store)) -> dict:
    tenant = _question_tenant()
    created = store.seed_parkinson_skills(tenant.id)
    invalidate_skill_router(tenant.id)
    return {"created": [_skill_payload(item) for item in created], "count": len(created)}


@router.post("/skills/preview", dependencies=[Depends(require_admin)])
def preview_skills(
    payload: SkillPreviewBody,
    store: PlatformStore = Depends(get_platform_store),
) -> dict:
    tenant = _question_tenant()
    skills = store.list_skills(tenant.id, enabled_only=True)
    matched = get_skill_router().match(
        tenant.id,
        skills,
        payload.question,
        sticky_names=get_sticky_skills().remaining("preview"),
        revision=store.skills_revision(tenant.id),
    )
    return {
        "question": payload.question,
        "skills": [
            {
                "name": item.skill.name,
                "title": item.skill.title,
                "type": item.skill.type,
                "score": round(item.score, 4),
                "sticky": item.sticky,
            }
            for item in matched
        ],
    }


def _dialogue_tenant_id() -> int | None:
    if scope_var.get().kind != "tenant":
        return None
    tenant = tenant_var.get()
    if tenant is None or tenant.status not in {"pending", "active", "suspended"}:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Организация не найдена или отклонена")
    return tenant.id


def _valid_session_id(value: str) -> bool:
    if not 8 <= len(value) <= 64:
        return False
    return all(char.isalnum() or char == "-" for char in value)


@router.get("/sessions", dependencies=[Depends(require_admin)])
def list_sessions(
    limit: int = Query(default=30, ge=1, le=100),
    before: str | None = Query(default=None, max_length=160),
    channel: str | None = Query(default=None, max_length=20),
    store: DialogueStore = Depends(get_dialogue_store),
    care=Depends(get_care_store),
) -> dict:
    tenant_id = _dialogue_tenant_id()
    items, next_before = store.list_sessions(
        tenant_id=tenant_id,
        limit=limit,
        before=before,
        channel=channel,
    )
    summary = care.delivery_summary([item.session_id for item in items], tenant_id=tenant_id) if tenant_id else {}
    return {
        "items": [
            {
                "session_id": item.session_id,
                "created_at": item.created_at,
                "updated_at": item.updated_at,
                "preview": item.preview,
                "message_count": item.message_count,
                "channels": item.channels,
                "last_channel": item.last_channel,
                "delivery": summary.get(item.session_id, {"last_status": "", "failed_count": 0, "last_kind": ""}),
            }
            for item in items
        ],
        "next_before": next_before,
    }


@router.get("/sessions/{session_id}", dependencies=[Depends(require_admin)])
def read_session(
    session_id: str,
    store: DialogueStore = Depends(get_dialogue_store),
    care=Depends(get_care_store),
) -> dict:
    if not _valid_session_id(session_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Диалог не найден")
    tenant_id = _dialogue_tenant_id()
    found = store.get(session_id, tenant_id=tenant_id)
    if found is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Диалог не найден")
    delivery = care.delivery_for_session(session_id, tenant_id=tenant_id) if tenant_id else {}
    profile = care.profile_for_session(session_id, tenant_id=tenant_id) if tenant_id else None
    tenant = tenant_var.get()
    tenant_slug = (getattr(tenant, "slug", None) or "legacy") if tenant else "legacy"
    trace_ids: set[int] = set()
    if trace_cache_enabled():
        try:
            trace_ids = trace_available_ids(tenant_slug, session_id)
        except TraceCacheError as exc:
            logger.warning("Cannot list trace files for %s: %s", session_id, exc)
    messages = []
    for item in found.messages:
        info = delivery.get(item.id)
        messages.append(
            {
                "id": item.id,
                "role": item.role,
                "content": item.content,
                "sources": item.sources,
                "created_at": item.created_at,
                "channel": item.channel,
                "trace_available": bool(item.role == "assistant" and item.id in trace_ids),
                "delivery": {
                    "status": info.status if info else ("delivered" if item.role == "assistant" else "received"),
                    "kind": info.kind if info else "dialog",
                    "external_message_id": info.external_message_id if info else "",
                    "error": info.error if info else "",
                    "care_message_id": info.care_message_id if info else None,
                },
            }
        )
    return {
        "session_id": found.session_id,
        "created_at": found.created_at,
        "updated_at": found.updated_at,
        "topic": found.topic,
        "channels": [
            channel
            for channel in ("widget", "max", "vk", "sms", "email")
            if any(item.channel == channel for item in found.messages)
        ],
        "profile_id": profile.id if profile else None,
        "messages": messages,
    }


@router.get("/sessions/{session_id}/messages/{message_id}/trace", dependencies=[Depends(require_admin)])
def read_message_trace(
    session_id: str,
    message_id: int,
    response: Response,
    store: DialogueStore = Depends(get_dialogue_store),
) -> dict:
    if not _valid_session_id(session_id) or message_id <= 0:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Трейс не найден")
    tenant_id = _dialogue_tenant_id()
    found = store.get(session_id, tenant_id=tenant_id)
    if found is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Диалог не найден")
    message = next((item for item in found.messages if item.id == message_id), None)
    if message is None or message.role != "assistant":
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Трейс не найден")
    tenant = tenant_var.get()
    tenant_slug = (getattr(tenant, "slug", None) or "legacy") if tenant else "legacy"
    try:
        trace = get_cached_trace(tenant_slug, session_id, message_id)
        file_info = trace_file_info(message_id)
    except TraceCacheError as exc:
        logger.warning("Cannot read trace %s/%s: %s", session_id, message_id, exc)
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Трейс не найден") from exc
    if trace is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Трейс не найден")
    response.headers["Cache-Control"] = "no-store"
    return {
        "message": {
            "id": message.id,
            "session_id": session_id,
            "role": message.role,
            "created_at": message.created_at,
            "channel": message.channel,
        },
        "trace": trace,
        "cache": {
            "path": file_info.relative_path if file_info else "",
            "sha256": file_info.sha256 if file_info else "",
            "bytes": file_info.bytes if file_info else 0,
        },
    }


# --- care settings -------------------------------------------------------


class CareSettingsPatch(BaseModel):
    enabled: bool | None = None
    nudge_enabled: bool | None = None
    contact_ask_enabled: bool | None = None
    outreach_enabled: bool | None = None
    shadow_mode: bool | None = None
    intro_text: str | None = Field(default=None, max_length=300)
    welcome_text: str | None = Field(default=None, max_length=2000)
    sms_enabled: bool | None = None
    sms_sender: str | None = Field(default=None, max_length=64)
    max_nudges_per_session: int | None = Field(default=None, ge=1, le=10)
    contact_ask_cooldown_days: int | None = Field(default=None, ge=0, le=90)


def _care_tenant_id() -> int:
    tenant_id = _dialogue_tenant_id()
    if tenant_id is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Настройки «Заботы» доступны в кабинете организации")
    return tenant_id


def _care_settings_payload(tenant_id: int, care) -> dict:
    item = care.settings_for(tenant_id)
    from packages.care.models import DEFAULT_INTRO, DEFAULT_WELCOME

    return {
        "enabled": item.enabled,
        "nudge_enabled": item.nudge_enabled,
        "contact_ask_enabled": item.contact_ask_enabled,
        "outreach_enabled": item.outreach_enabled,
        "shadow_mode": item.shadow_mode,
        "intro_text": item.intro_text or DEFAULT_INTRO,
        "welcome_text": item.welcome_text or DEFAULT_WELCOME,
        "sms_enabled": item.sms_enabled,
        "sms_sender": item.sms_sender,
        "max_nudges_per_session": item.max_nudges_per_session,
        "contact_ask_cooldown_days": item.contact_ask_cooldown_days,
    }


@router.get("/care/settings", dependencies=[Depends(require_admin)])
def care_settings(care=Depends(get_care_store)) -> dict:
    return _care_settings_payload(_care_tenant_id(), care)


@router.patch("/care/settings", dependencies=[Depends(require_admin)])
def patch_care_settings(body: CareSettingsPatch, care=Depends(get_care_store)) -> dict:
    tenant_id = _care_tenant_id()
    care.update_settings(tenant_id, **body.model_dump(exclude_none=True))
    return _care_settings_payload(tenant_id, care)


@router.post("/care/mock/start", dependencies=[Depends(require_admin)])
def care_mock_start(
    dialogue: DialogueStore = Depends(get_dialogue_store),
    care=Depends(get_care_store),
) -> dict:
    if not settings.care_dev_mode:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found")
    tenant_id = _care_tenant_id()
    from apps.api.app.api.routes.care import _bind_started
    from apps.api.app.channels import max_bot_username
    from uuid import uuid4

    account = care.account_for_tenant(tenant_id, "max")
    if account is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "Канал MAX не настроен для организации")
    profile = care.create_profile(tenant_id, name="Тестовый пользователь", role="patient")
    session_id = f"mock-{tenant_id}-{uuid4().hex[:12]}"
    dialogue.record_user_message(
        session_id,
        tenant_id=tenant_id,
        text="Здравствуйте! Хочу спросить про упражнения.",
        channel="widget",
        topic="упражнения",
    )
    care.link_session(profile.id, session_id, tenant_id=tenant_id, linked_by="mock")
    token = care.create_link_token(
        tenant_id=tenant_id,
        profile_id=profile.id,
        channel="max",
        session_id=session_id,
        account_id=account.id,
    )
    chat_id = f"mock-{tenant_id}-{uuid4().hex[:8]}"
    bound = _bind_started(
        token=token,
        user_id=chat_id,
        chat_id=chat_id,
        dialogue=dialogue,
        care=care,
        account=account,
    )
    username = max_bot_username(account) or settings.max_bot_username or "mock_bot"
    return {
        **bound,
        "chat_id": chat_id,
        "token": token,
        "deep_link": f"https://max.ru/{username}?start={token}",
    }


@router.post("/care/mock/message", dependencies=[Depends(require_admin)])
def care_mock_message(
    body: dict,
    dialogue: DialogueStore = Depends(get_dialogue_store),
    care=Depends(get_care_store),
) -> dict:
    if not settings.care_dev_mode:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found")
    from apps.api.app.api.routes.care import mock_message

    return mock_message(
        body=body,
        dialogue=dialogue,
        care=care,
        tenant_id=_care_tenant_id(),
    )


# --- care profiles -------------------------------------------------------


def _mask_contact(value: str, channel: str) -> str:
    import re

    text = (value or "").strip()
    if not text:
        return "—"
    if channel == "phone":
        digits = re.sub(r"\D", "", text)
        if len(digits) >= 4:
            return f"+7 *** ***-**-{digits[-2:]}"
        return "***"
    if channel == "email":
        local, _, domain = text.partition("@")
        return f"{local[:1]}***@{domain}" if domain else "***"
    if channel in {"max", "vk"}:
        handle = text.lstrip("@")
        return f"@{handle[:2]}***" if handle else "—"
    return "***"


def _care_profile_payload(profile, care, *, reveal: bool) -> dict:
    import json

    from packages.care.profile import build_digest

    contacts = care.contact_for_profile(profile.id, tenant_id=profile.tenant_id)
    consents = care.consents_for_profile(profile.id, tenant_id=profile.tenant_id)
    latest: dict[tuple[str, str], bool] = {}
    for item in consents:
        key = (item.scope, item.channel or "")
        if key not in latest:
            latest[key] = bool(item.granted and not item.revoked_at)
    consent_state = {
        "profile_storage": latest.get(("profile_storage", ""), False),
        "care_messaging": {
            channel: latest.get(("care_messaging", channel), False)
            for channel in ("max", "sms", "email")
        },
    }
    channels = []
    for item in contacts:
        if item.channel not in channels:
            channels.append(item.channel)
    try:
        card = json.loads(profile.card_json or "{}")
    except json.JSONDecodeError:
        card = {}
    summary = ""
    if isinstance(card, dict):
        case = card.get("case")
        if isinstance(case, dict):
            summary = str(case.get("summary") or "")
    facts = care.profile_facts(profile.id, tenant_id=profile.tenant_id)
    digest = build_digest(profile.card_json, facts)
    payload = {
        "id": profile.id,
        "name": profile.name or "",
        "role": profile.role,
        "status": profile.status,
        "preferred_channel": profile.preferred_channel,
        "last_activity_at": profile.last_activity_at,
        "contact_asked_at": profile.contact_asked_at,
        "paused_until": profile.paused_until,
        "card_version": profile.card_version,
        "summary": summary[:400],
        "digest": digest,
        "channels": channels,
        "contacts": [
            {
                "channel": item.channel,
                "value": item.value if reveal else _mask_contact(item.value, item.channel),
                "normalized": item.normalized if reveal else _mask_contact(item.normalized, item.channel),
                "status": item.status,
                "source": item.source,
                "verified_at": item.verified_at,
            }
            for item in contacts
        ],
        "consent_state": consent_state,
    }
    if reveal:
        payload["sessions"] = care.sessions_for_profile(
            profile.id,
            tenant_id=profile.tenant_id,
        )
        payload["consents"] = [
            {
                "scope": item.scope,
                "channel": item.channel,
                "granted": item.granted,
                "source": item.source,
                "text_version": item.text_version,
                "created_at": item.created_at,
                "revoked_at": item.revoked_at,
            }
            for item in consents
        ]
    return payload


@router.get("/care/profiles", dependencies=[Depends(require_admin)])
def care_profiles(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    care=Depends(get_care_store),
) -> dict:
    tenant_id = _care_tenant_id()
    items = care.list_profiles(tenant_id=tenant_id, limit=limit, offset=offset)
    return {
        "items": [_care_profile_payload(item, care, reveal=False) for item in items],
        "total": care.count_profiles(tenant_id=tenant_id),
        "limit": limit,
        "offset": offset,
    }


@router.get("/care/profiles/{profile_id}", dependencies=[Depends(require_admin)])
def care_profile(profile_id: int, care=Depends(get_care_store)) -> dict:
    tenant_id = _care_tenant_id()
    profile = care.get_profile(profile_id, tenant_id=tenant_id)
    if profile is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Профиль не найден")
    return _care_profile_payload(profile, care, reveal=True)
