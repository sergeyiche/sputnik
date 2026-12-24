"""Public voice endpoints for the widget.

Audio is treated as transient: it is forwarded to the configured provider and
never written to disk or to the dialogue history. Only the recognized text is
returned to the widget.
"""

from __future__ import annotations

import logging
import os
from pathlib import PurePath

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response
from pydantic import BaseModel, Field

from apps.api.app.api.routes.widget import _present
from apps.api.app.deps import get_platform_store
from packages.platform.store import PlatformStore
from packages.voice.base import (
    VoiceProviderError,
    VoiceUnavailable,
    get_voice_provider,
    voice_available,
)

logger = logging.getLogger(__name__)
router = APIRouter(tags=["voice"])

MAX_AUDIO_BYTES = int(os.getenv("VOICE_MAX_AUDIO_BYTES", str(10 * 1024 * 1024)))
MAX_TTS_CHARS = int(os.getenv("VOICE_MAX_TTS_CHARS", "4000"))

# GigaChat accepts these audio MIME types. Browsers may add a codecs suffix.
_ALLOWED_AUDIO = {
    "audio/webm",
    "audio/mp4",
    "audio/mpeg",
    "audio/mp3",
    "audio/wav",
    "audio/x-wav",
    "audio/wave",
    "audio/x-pn-wav",
    "audio/ogg",
    "audio/x-ogg",
    "audio/opus",
    "audio/x-m4a",
    "audio/m4a",
}
_EXTENSION_TYPES = {
    ".webm": "audio/webm",
    ".mp4": "audio/mp4",
    ".m4a": "audio/mp4",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".ogg": "audio/x-ogg",
    ".opus": "audio/opus",
    ".oga": "audio/x-ogg",
    ".weba": "audio/webm",
}


def _audio_type(upload: UploadFile) -> str:
    declared = (upload.content_type or "").split(";", 1)[0].strip().lower()
    if declared in _ALLOWED_AUDIO:
        # GigaChat expects audio/x-ogg for Ogg packets.
        if declared == "audio/ogg":
            return "audio/x-ogg"
        return declared
    suffix = PurePath(upload.filename or "").suffix.lower()
    fallback = _EXTENSION_TYPES.get(suffix)
    if fallback:
        return fallback
    raise HTTPException(415, "Неподдерживаемый формат аудио")


def _require_voice(store: PlatformStore):
    tenant = _present()
    row = store.settings_for(tenant.id)
    if not row.voice_enabled:
        raise HTTPException(404, "Голосовая поддержка выключена")
    if not voice_available():
        raise HTTPException(503, "Голосовой провайдер не настроен")
    return tenant, row


class SynthesizeBody(BaseModel):
    text: str = Field(..., min_length=1, max_length=MAX_TTS_CHARS)


@router.post("/v1/voice/transcribe")
async def transcribe(
    file: UploadFile = File(...),
    store: PlatformStore = Depends(get_platform_store),
):
    _require_voice(store)
    content_type = _audio_type(file)
    audio = await file.read()
    if not audio:
        raise HTTPException(400, "Пустая запись")
    if len(audio) > MAX_AUDIO_BYTES:
        raise HTTPException(413, "Запись слишком большая")
    provider = get_voice_provider()
    if provider is None:
        raise HTTPException(503, "Голосовой провайдер не настроен")
    try:
        text = await run_in_threadpool(
            provider.transcribe,
            audio,
            content_type=content_type,
            filename=file.filename or "question.webm",
        )
    except VoiceUnavailable as exc:
        logger.info("Voice transcription unavailable: %s", type(exc).__name__)
        raise HTTPException(503, "Голосовой провайдер не настроен") from exc
    except VoiceProviderError as exc:
        logger.info("Voice transcription failed: %s", type(exc).__name__)
        raise HTTPException(502, "Не удалось распознать речь") from exc
    return {"text": text}


@router.post("/v1/voice/synthesize")
def synthesize(
    payload: SynthesizeBody,
    store: PlatformStore = Depends(get_platform_store),
):
    _require_voice(store)
    provider = get_voice_provider()
    if provider is None:
        raise HTTPException(503, "Голосовой провайдер не настроен")
    try:
        audio = provider.synthesize(payload.text)
    except VoiceUnavailable as exc:
        logger.info("Voice synthesis unavailable: %s", type(exc).__name__)
        raise HTTPException(503, "Голосовой провайдер не настроен") from exc
    except VoiceProviderError as exc:
        logger.info("Voice synthesis failed: %s", type(exc).__name__)
        raise HTTPException(502, "Не удалось озвучить ответ") from exc
    if not audio.data:
        raise HTTPException(502, "Провайдер вернул пустое аудио")
    return Response(
        content=audio.data,
        media_type=audio.content_type,
        headers={"Cache-Control": "no-store"},
    )
