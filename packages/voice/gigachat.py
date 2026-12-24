"""GigaChat speech provider.

Recognition uses the GigaASR endpoint of the Cloud.ru foundation-models API.
Synthesis uses its SaluteSpeech realtime endpoint over WebSocket. Both are
documented in ``docs/speech.md`` and authenticated by a single speech token.

A different vendor can be added behind :class:`VoiceProvider` without touching
the widget or the chat API.
"""

from __future__ import annotations

import base64
import io
import json
import logging
import os
import re
import subprocess
import wave
from dataclasses import dataclass

import httpx
import websocket

from packages.voice.base import (
    SynthesizedAudio,
    VoiceProviderError,
    VoiceUnavailable,
)

logger = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://foundation-models.api.cloud.ru"
DEFAULT_STT_MODEL = "GigaChat/GigaASR"
DEFAULT_TTS_MODEL = "GigaChat/SaluteSpeech"
DEFAULT_TTS_VOICE = "Mer-Operator"
DEFAULT_LANGUAGE = "ru"
DEFAULT_TIMEOUT = 60.0
DEFAULT_MAX_AUDIO_BYTES = 10 * 1024 * 1024
DEFAULT_TTS_CHUNK_CHARS = 350

# GigaASR accepts these formats (docs/speech.md and live check).
_SUPPORTED_STT_TYPES = {
    "audio/wav",
    "audio/x-wav",
    "audio/wave",
    "audio/x-pn-wav",
    "audio/mpeg",
    "audio/mp3",
    "audio/flac",
    "audio/x-flac",
    "audio/ogg",
    "audio/opus",
    "audio/x-ogg",
}


def _clean_transcript(text: str) -> str:
    value = (text or "").strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'", "«", "»"}:
        value = value[1:-1].strip()
    if value.startswith("«") and value.endswith("»"):
        value = value[1:-1].strip()
    return value


def _convert_to_wav(audio: bytes, *, timeout: float) -> bytes:
    """Transcode browser video/audio containers to 16 kHz mono WAV."""
    try:
        import imageio_ffmpeg
    except ImportError as exc:  # pragma: no cover - dependency is in requirements
        raise VoiceProviderError("Не удалось подготовить аудио для распознавания") from exc
    try:
        ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
        result = subprocess.run(
            [
                ffmpeg,
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                "pipe:0",
                "-f",
                "wav",
                "-acodec",
                "pcm_s16le",
                "-ar",
                "16000",
                "-ac",
                "1",
                "pipe:1",
            ],
            input=audio,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        logger.info("Audio normalization failed: %s", type(exc).__name__)
        raise VoiceProviderError("Не удалось подготовить аудио для распознавания") from exc
    if result.returncode != 0 or not result.stdout:
        logger.info("Audio normalization returned %s", result.returncode)
        raise VoiceProviderError("Не удалось подготовить аудио для распознавания")
    return result.stdout


def _split_tts_text(text: str, max_chars: int) -> list[str]:
    """Split text on sentence boundaries, keeping each request small.

    The realtime TTS service can fail on a long combined answer even when each
    sentence works on its own. Sentence-sized requests avoid that upstream
    failure and keep playback deterministic.
    """
    normalized = " ".join((text or "").split())
    if not normalized:
        return []
    if len(normalized) <= max_chars:
        return [normalized]

    sentences = re.split(r"(?<=[.!?…])\s+", normalized)
    chunks: list[str] = []
    current = ""

    def flush() -> None:
        nonlocal current
        if current:
            chunks.append(current)
            current = ""

    for sentence in sentences:
        sentence = sentence.strip()
        if not sentence:
            continue
        if len(sentence) > max_chars:
            flush()
            piece = ""
            for word in sentence.split():
                if len(word) > max_chars:
                    if piece:
                        chunks.append(piece)
                        piece = ""
                    for start in range(0, len(word), max_chars):
                        chunks.append(word[start : start + max_chars])
                    continue
                candidate = f"{piece} {word}".strip()
                if len(candidate) > max_chars:
                    if piece:
                        chunks.append(piece)
                    piece = word
                else:
                    piece = candidate
            if piece:
                chunks.append(piece)
            continue
        candidate = f"{current} {sentence}".strip()
        if len(candidate) > max_chars:
            flush()
            current = sentence
        else:
            current = candidate
    flush()
    return chunks


def _pcm_to_wav(pcm: bytes, *, channels: int = 1, rate: int = 24000) -> bytes:
    output = io.BytesIO()
    with wave.open(output, "wb") as wav:
        wav.setnchannels(channels)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(pcm)
    return output.getvalue()


@dataclass(frozen=True)
class GigaChatVoiceSettings:
    token: str
    base_url: str
    stt_model: str
    tts_model: str
    tts_voice: str
    language: str
    temperature: float
    timeout: float
    max_audio_bytes: int
    tts_chunk_chars: int = DEFAULT_TTS_CHUNK_CHARS

    @classmethod
    def from_env(cls) -> GigaChatVoiceSettings:
        token = (
            os.getenv("GIGACHAT_SPEECH_TOKEN", "").strip()
            or os.getenv("GIGACHAT_ASR_TOKEN", "").strip()
        )
        try:
            timeout = float(os.getenv("GIGACHAT_SPEECH_TIMEOUT", str(DEFAULT_TIMEOUT)))
        except ValueError:
            timeout = DEFAULT_TIMEOUT
        try:
            temperature = float(os.getenv("GIGACHAT_SPEECH_TEMPERATURE", "0.0"))
        except ValueError:
            temperature = 0.0
        try:
            max_bytes = int(
                os.getenv("VOICE_MAX_AUDIO_BYTES", str(DEFAULT_MAX_AUDIO_BYTES))
            )
        except ValueError:
            max_bytes = DEFAULT_MAX_AUDIO_BYTES
        try:
            chunk_chars = int(
                os.getenv("GIGACHAT_SPEECH_TTS_CHUNK_CHARS", str(DEFAULT_TTS_CHUNK_CHARS))
            )
        except ValueError:
            chunk_chars = DEFAULT_TTS_CHUNK_CHARS
        return cls(
            token=token,
            base_url=os.getenv("GIGACHAT_SPEECH_BASE_URL", DEFAULT_BASE_URL).rstrip("/"),
            stt_model=os.getenv("GIGACHAT_SPEECH_STT_MODEL", DEFAULT_STT_MODEL),
            tts_model=os.getenv("GIGACHAT_SPEECH_TTS_MODEL", DEFAULT_TTS_MODEL),
            tts_voice=os.getenv("GIGACHAT_SPEECH_TTS_VOICE", DEFAULT_TTS_VOICE),
            language=os.getenv("GIGACHAT_SPEECH_LANGUAGE", DEFAULT_LANGUAGE),
            temperature=min(1.0, max(0.0, temperature)),
            timeout=max(1.0, timeout),
            max_audio_bytes=max(64 * 1024, max_bytes),
            tts_chunk_chars=max(80, min(2000, chunk_chars)),
        )

    @property
    def realtime_url(self) -> str:
        override = os.getenv("GIGACHAT_SPEECH_REALTIME_URL", "").strip()
        if override:
            return override
        if self.base_url.startswith("https://"):
            return f"wss://{self.base_url[len('https://'):]}/v1/realtime"
        if self.base_url.startswith("http://"):
            return f"ws://{self.base_url[len('http://'):]}/v1/realtime"
        return f"{self.base_url}/v1/realtime"


class GigaChatVoiceProvider:
    name = "gigachat"

    def __init__(self, settings: GigaChatVoiceSettings | None = None) -> None:
        self._settings = settings or GigaChatVoiceSettings.from_env()

    @property
    def available(self) -> bool:
        return bool(self._settings.token)

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._settings.token}",
            "Accept": "application/json, text/plain",
        }

    def transcribe(
        self,
        audio: bytes,
        *,
        content_type: str,
        filename: str = "question.webm",
    ) -> str:
        if not audio:
            return ""
        if not self._settings.token:
            raise VoiceUnavailable("Ключ GigaChat Speech не задан")
        if len(audio) > self._settings.max_audio_bytes:
            raise VoiceUnavailable("Аудио длиннее допустимого размера")
        normalized_type = content_type
        normalized_name = filename
        payload = audio
        if content_type.lower() not in _SUPPORTED_STT_TYPES:
            payload = _convert_to_wav(audio, timeout=self._settings.timeout)
            normalized_type = "audio/wav"
            normalized_name = "question.wav"
        try:
            with httpx.Client(timeout=self._settings.timeout) as client:
                response = client.post(
                    f"{self._settings.base_url}/v1/audio/transcriptions",
                    headers=self._headers(),
                    data={
                        "model": self._settings.stt_model,
                        "response_format": "text",
                        "language": self._settings.language,
                        "temperature": str(self._settings.temperature),
                    },
                    files={"file": (normalized_name, payload, normalized_type)},
                )
        except httpx.HTTPError as exc:
            logger.info("GigaASR request failed: %s", type(exc).__name__)
            raise VoiceProviderError("Не удалось распознать речь") from exc
        if response.status_code >= 400:
            logger.info("GigaASR returned HTTP %s", response.status_code)
            raise VoiceProviderError("Не удалось распознать речь")
        text = response.text
        if response.headers.get("content-type", "").startswith("application/json"):
            try:
                payload = response.json()
                if isinstance(payload, dict):
                    text = str(payload.get("text") or payload.get("result") or "")
            except ValueError:
                pass
        return _clean_transcript(text)

    def _synthesize_pcm(self, text: str, *, voice: str | None = None) -> bytes:
        """Synthesize one request and return raw PCM (24 kHz, mono, s16le)."""
        try:
            connection = websocket.create_connection(
                self._settings.realtime_url,
                header=[f"Authorization: Bearer {self._settings.token}"],
                suppress_origin=True,
                timeout=self._settings.timeout,
            )
        except Exception as exc:  # noqa: BLE001 - websocket-client raises its own errors
            logger.info("GigaChat TTS connection failed: %s", type(exc).__name__)
            raise VoiceProviderError("Не удалось озвучить ответ") from exc

        pcm = bytearray()
        try:
            connection.send(
                json.dumps(
                    {
                        "type": "response.create",
                        "model": self._settings.tts_model,
                        "response": {
                            "output_modalities": ["audio"],
                            "audio": {
                                "output": {
                                    "format": {"type": "audio/pcm", "rate": 24000},
                                    "voice": voice or self._settings.tts_voice,
                                    "speed": 1.0,
                                }
                            },
                            "input": [
                                {
                                    "type": "message",
                                    "role": "user",
                                    "content": [{"type": "input_text", "text": text}],
                                }
                            ],
                        },
                    },
                    ensure_ascii=False,
                )
            )
            while True:
                raw = connection.recv()
                if not raw:
                    raise VoiceProviderError("Соединение закрыто до завершения озвучки")
                event = json.loads(raw)
                event_type = event.get("type")
                if event_type == "response.output_audio.delta":
                    pcm.extend(base64.b64decode(event.get("delta", "")))
                elif event_type == "error":
                    error = event.get("error") or {}
                    logger.info(
                        "GigaChat TTS error event: %s",
                        error.get("code") or error.get("type") or "unknown",
                    )
                    raise VoiceProviderError("GigaChat Speech вернул ошибку")
                elif event_type == "response.done":
                    status = event.get("response", {}).get("status")
                    if status in {"failed", "cancelled", "incomplete"}:
                        raise VoiceProviderError("GigaChat Speech не завершил озвучку")
                    break
        except VoiceProviderError:
            raise
        except Exception as exc:  # noqa: BLE001 - network/websocket failures
            logger.info("GigaChat TTS failed: %s", type(exc).__name__)
            raise VoiceProviderError("Не удалось озвучить ответ") from exc
        finally:
            try:
                connection.close()
            except Exception:  # noqa: BLE001 - cleanup is best-effort
                pass

        if not pcm:
            raise VoiceProviderError("Сервер не вернул аудио")
        return bytes(pcm)

    def _synthesize_chunk(
        self, text: str, *, voice: str | None = None, depth: int = 0
    ) -> bytes:
        """Try a chunk, retry it, then recursively split it if the service fails."""
        last_error: VoiceProviderError | None = None
        for _ in range(2):
            try:
                return self._synthesize_pcm(text, voice=voice)
            except VoiceProviderError as exc:
                last_error = exc
        assert last_error is not None
        parts = _split_tts_text(text, max(20, len(text) // 2))
        if len(parts) <= 1 or depth >= 3:
            raise last_error
        pcm = bytearray()
        for part in parts:
            pcm.extend(self._synthesize_chunk(part, voice=voice, depth=depth + 1))
        return bytes(pcm)

    def synthesize(self, text: str, *, voice: str | None = None) -> SynthesizedAudio:
        if not text.strip():
            raise VoiceUnavailable("Пустой текст для озвучки")
        if not self._settings.token:
            raise VoiceUnavailable("Ключ GigaChat Speech не задан")
        chunks = _split_tts_text(text, self._settings.tts_chunk_chars)
        if not chunks:
            raise VoiceUnavailable("Пустой текст для озвучки")
        pcm = bytearray()
        for chunk in chunks:
            pcm.extend(self._synthesize_chunk(chunk, voice=voice))
        if not pcm:
            raise VoiceProviderError("Сервер не вернул аудио")
        return SynthesizedAudio(_pcm_to_wav(bytes(pcm)), "audio/wav")


def get_gigachat_voice_provider() -> GigaChatVoiceProvider:
    return GigaChatVoiceProvider()
