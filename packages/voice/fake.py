"""Deterministic provider for unit tests and local UI development."""

from __future__ import annotations

from packages.voice.base import SynthesizedAudio

# 1 kHz mono 8-bit WAV with a short silence — enough for <audio> playback tests.
_SILENT_WAV = (
    b"RIFF\x24\x00\x00\x00WAVEfmt \x10\x00\x00\x00\x01\x00\x01\x00"
    b"\x40\x1f\x00\x00\x40\x1f\x00\x00\x01\x00\x08\x00data\x00\x00\x00\x00"
)


class FakeVoiceProvider:
    name = "fake"

    @property
    def available(self) -> bool:
        return True

    def transcribe(
        self,
        audio: bytes,
        *,
        content_type: str,
        filename: str = "question.webm",
    ) -> str:
        return "Тестовый голосовой вопрос" if audio else ""

    def synthesize(self, text: str, *, voice: str | None = None) -> SynthesizedAudio:
        return SynthesizedAudio(_SILENT_WAV, "audio/wav")
