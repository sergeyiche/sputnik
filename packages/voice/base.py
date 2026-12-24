"""Provider-neutral speech interface.

A provider combines speech recognition and speech synthesis. The widget and
the API only know this interface: replacing the vendor must not change the
chat contract or the widget code.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Protocol


class VoiceError(Exception):
    """Base voice error."""


class VoiceUnavailable(VoiceError):
    """The provider is not configured or cannot handle the operation."""


class VoiceProviderError(VoiceError):
    """An upstream voice provider failed."""


@dataclass(frozen=True)
class SynthesizedAudio:
    data: bytes
    content_type: str


class VoiceProvider(Protocol):
    name: str

    @property
    def available(self) -> bool:
        """Whether both recognition and synthesis are ready to use."""

    def transcribe(
        self,
        audio: bytes,
        *,
        content_type: str,
        filename: str = "question.webm",
    ) -> str:
        """Return text recognized from the audio."""

    def synthesize(self, text: str, *, voice: str | None = None) -> SynthesizedAudio:
        """Return an audio file with the synthesized text."""


def get_voice_provider() -> VoiceProvider | None:
    """Return the configured provider or ``None`` when voice is not ready."""
    name = os.getenv("VOICE_PROVIDER", "gigachat").strip().lower()
    if name in {"", "none", "off", "disabled"}:
        return None
    if name == "gigachat":
        from packages.voice.gigachat import GigaChatVoiceProvider

        return GigaChatVoiceProvider()
    if name == "fake":
        from packages.voice.fake import FakeVoiceProvider

        return FakeVoiceProvider()
    raise VoiceUnavailable(f"Неизвестный голосовой провайдер: {name}")


def voice_available() -> bool:
    """Whether the server has a fully configured voice provider."""
    try:
        provider = get_voice_provider()
    except VoiceError:
        return False
    return bool(provider is not None and provider.available)
