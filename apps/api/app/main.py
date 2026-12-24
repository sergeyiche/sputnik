import asyncio
import logging
from contextlib import asynccontextmanager

from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

load_dotenv()

from apps.api.app.agent_auth import AgentAuthMiddleware
from apps.api.app.agent_errors import AgentApiError
from apps.api.app.logging_config import configure_logging

configure_logging()

from apps.api.app.api.routes import admin, agent, care, chat, gigachat, health, knowledge, platform, quality, suggestions, voice, widget
from apps.api.app.config import settings
from apps.api.app.host_middleware import PlatformHostMiddleware

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    worker_task = None
    stop = None
    email_task = None
    email_stop = None
    max_tasks: list[asyncio.Task] = []
    max_stop = None
    if settings.care_enabled:
        try:
            from apps.api.app.bootstrap import bootstrap_channel_accounts

            bootstrap_channel_accounts()
        except Exception:  # noqa: BLE001 - log and keep the existing channels running
            logger.exception("channel bootstrap failed")
    if settings.care_enabled and settings.max_mode == "polling":
        from apps.api.app.deps import get_care_store
        from packages.care.max_polling import run_max_polling

        max_stop = asyncio.Event()
        for account in get_care_store().list_accounts(provider="max", active_only=True):
            if account.mode != "live":
                continue
            max_tasks.append(
                asyncio.create_task(run_max_polling(account, stop=max_stop))
            )
    if settings.care_enabled and settings.care_email_worker_enabled:
        from packages.care.email_worker import run_email_worker

        email_stop = asyncio.Event()
        email_task = asyncio.create_task(
            run_email_worker(stop=email_stop, poll_seconds=settings.care_email_poll_seconds)
        )
    if settings.care_enabled and settings.care_worker_enabled:
        from apps.api.app.deps import get_care_service
        from packages.care.worker import start_worker

        worker_task, stop = start_worker(
            get_care_service(),
            tick_seconds=settings.care_tick_seconds,
        )
    try:
        yield
    finally:
        if stop is not None:
            stop.set()
        if max_stop is not None:
            max_stop.set()
        if email_stop is not None:
            email_stop.set()
        if worker_task is not None:
            await worker_task
        if email_task is not None:
            await email_task
        for task in max_tasks:
            await task


app = FastAPI(
    lifespan=lifespan,
    title="Parkinson Support Assistant API",
    description=(
        "RAG-ассистент для поддержки людей с болезнью Паркинсона. "
        "Эндпоинты: /health, /v1/knowledge/status, /v1/chat, /v1/session, "
        "/v1/suggestions/starter"
    ),
    version="0.1.0",
)

app.add_middleware(AgentAuthMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(PlatformHostMiddleware)

app.include_router(health.router)
app.include_router(gigachat.router)
app.include_router(knowledge.router)
app.include_router(chat.router)
app.include_router(care.router)
app.include_router(suggestions.router)
app.include_router(admin.router)
app.include_router(agent.admin_router)
app.include_router(agent.agent_router)
app.include_router(quality.router)
app.include_router(platform.router)
app.include_router(widget.router)
app.include_router(voice.router)


@app.exception_handler(AgentApiError)
async def _agent_api_error(_request, exc: AgentApiError):
    return exc.response()


@app.get("/")
async def root() -> dict:
    return {
        "service": "Parkinson Support Assistant API",
        "version": "0.1.0",
        "docs": "/docs",
        "health": "/health",
        "endpoints": {
            "knowledge_status": "GET /v1/knowledge/status",
            "chat": "POST /v1/chat",
            "session": "GET /v1/session",
            "starter_suggestions": "GET /v1/suggestions/starter?count=3",
            "admin": "/v1/admin/* (требуется вход)",
            "agent": "/v1/agent/* (нужен bearer-токен)",
            "gigachat_test": "GET /v1/gigachat/auth/test",
        },
    }
