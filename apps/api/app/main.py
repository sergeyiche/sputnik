import asyncio
from contextlib import asynccontextmanager

from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

load_dotenv()

from apps.api.app.logging_config import configure_logging

configure_logging()

from apps.api.app.api.routes import admin, care, chat, gigachat, health, knowledge, platform, suggestions, widget
from apps.api.app.config import settings
from apps.api.app.host_middleware import PlatformHostMiddleware


@asynccontextmanager
async def lifespan(_app: FastAPI):
    worker_task = None
    stop = None
    max_task = None
    max_stop = None
    if settings.care_enabled and settings.max_mode == "polling" and settings.max_token:
        from packages.care.max_polling import run_max_polling
        from packages.messaging.max.adapter import MaxBotAdapter

        max_stop = asyncio.Event()
        max_task = asyncio.create_task(
            run_max_polling(
                MaxBotAdapter(
                    token=settings.max_token,
                    api_base=settings.max_api_base,
                    ca_bundle=settings.max_ca_bundle_file,
                ),
                stop=max_stop,
            )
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
        if worker_task is not None:
            await worker_task
        if max_task is not None:
            await max_task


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
app.include_router(platform.router)
app.include_router(widget.router)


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
            "gigachat_test": "GET /v1/gigachat/auth/test",
        },
    }
