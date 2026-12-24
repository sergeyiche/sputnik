"""GigaChat Speech adapter tests (no network)."""

from __future__ import annotations

import base64
import io
import json
import subprocess
import wave

import imageio_ffmpeg
import pytest

from packages.voice.base import VoiceProviderError, VoiceUnavailable
from packages.voice import gigachat as gigachat_voice
from packages.voice.gigachat import (
    GigaChatVoiceProvider,
    GigaChatVoiceSettings,
    _split_tts_text,
)


def _settings(**overrides: object) -> GigaChatVoiceSettings:
    values = {
        "token": "test-token",
        "base_url": "https://foundation-models.api.cloud.ru",
        "stt_model": "GigaChat/GigaASR",
        "tts_model": "GigaChat/SaluteSpeech",
        "tts_voice": "Mer-Operator",
        "language": "ru",
        "temperature": 0.0,
        "timeout": 30.0,
        "max_audio_bytes": 1024,
    }
    values.update(overrides)
    return GigaChatVoiceSettings(**values)  # type: ignore[arg-type]


class _FakeResponse:
    def __init__(self, *, status_code: int = 200, content_type: str = "text/plain") -> None:
        self.status_code = status_code
        self.headers = {"content-type": content_type}
        self.text = "Привет, как дела?"

    def json(self) -> dict:
        return {"text": self.text}


class _FakeHttpClient:
    calls: list[dict] = []

    def __init__(self, **kwargs: object) -> None:
        self.kwargs = kwargs

    def __enter__(self) -> _FakeHttpClient:
        return self

    def __exit__(self, *args: object) -> bool:
        return False

    def post(self, url: str, **kwargs: object) -> _FakeResponse:
        type(self).calls.append({"url": url, **kwargs})
        return _FakeResponse()


class _FakeWebSocket:
    sent: list[dict] = []
    events: list[str] = []

    def __init__(self, *args: object, **kwargs: object) -> None:
        self.kwargs = kwargs

    def send(self, raw: str) -> None:
        type(self).sent.append(json.loads(raw))

    def recv(self) -> str:
        return type(self).events.pop(0)

    def close(self) -> None:
        return None


def test_transcribe_sends_audio_to_cloud_asr(monkeypatch: pytest.MonkeyPatch) -> None:
    _FakeHttpClient.calls = []
    monkeypatch.setattr(gigachat_voice.httpx, "Client", _FakeHttpClient)
    provider = GigaChatVoiceProvider(settings=_settings())

    text = provider.transcribe(b"audio", content_type="audio/wav", filename="question.wav")

    assert text == "Привет, как дела?"
    call = _FakeHttpClient.calls[0]
    assert call["url"] == "https://foundation-models.api.cloud.ru/v1/audio/transcriptions"
    assert call["data"]["model"] == "GigaChat/GigaASR"
    assert call["data"]["language"] == "ru"
    assert call["files"] == {"file": ("question.wav", b"audio", "audio/wav")}
    assert call["headers"]["Authorization"] == "Bearer test-token"


def test_transcribe_handles_json_response(monkeypatch: pytest.MonkeyPatch) -> None:
    class JsonClient(_FakeHttpClient):
        def post(self, url: str, **kwargs: object) -> _FakeResponse:
            return _FakeResponse(content_type="application/json")

    monkeypatch.setattr(gigachat_voice.httpx, "Client", JsonClient)
    provider = GigaChatVoiceProvider(settings=_settings())

    assert provider.transcribe(b"audio", content_type="audio/wav") == "Привет, как дела?"


def test_transcribe_raises_voice_error_on_http_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    class BadClient(_FakeHttpClient):
        def post(self, url: str, **kwargs: object) -> _FakeResponse:
            return _FakeResponse(status_code=400)

    monkeypatch.setattr(gigachat_voice.httpx, "Client", BadClient)
    provider = GigaChatVoiceProvider(settings=_settings())

    with pytest.raises(VoiceProviderError):
        provider.transcribe(b"audio", content_type="audio/wav")


def test_transcribe_rejects_too_large_audio_before_network(monkeypatch: pytest.MonkeyPatch) -> None:
    _FakeHttpClient.calls = []
    monkeypatch.setattr(gigachat_voice.httpx, "Client", _FakeHttpClient)
    provider = GigaChatVoiceProvider(settings=_settings())

    with pytest.raises(VoiceUnavailable):
        provider.transcribe(b"x" * 2048, content_type="audio/wav")
    assert _FakeHttpClient.calls == []


def test_empty_audio_is_not_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    _FakeHttpClient.calls = []
    monkeypatch.setattr(gigachat_voice.httpx, "Client", _FakeHttpClient)
    provider = GigaChatVoiceProvider(settings=_settings())

    assert provider.transcribe(b"", content_type="audio/wav") == ""
    assert _FakeHttpClient.calls == []


def test_missing_token_makes_provider_unavailable() -> None:
    provider = GigaChatVoiceProvider(settings=_settings(token=""))
    assert provider.available is False
    with pytest.raises(VoiceUnavailable):
        provider.transcribe(b"audio", content_type="audio/wav")


def test_synthesize_uses_realtime_websocket(monkeypatch: pytest.MonkeyPatch) -> None:
    pcm = b"\x01\x00\x02\x00"
    _FakeWebSocket.sent = []
    _FakeWebSocket.events = [
        json.dumps({"type": "response.output_audio.delta", "delta": base64.b64encode(pcm).decode()}),
        json.dumps({"type": "response.done", "response": {"status": "completed"}}),
    ]
    monkeypatch.setattr(gigachat_voice.websocket, "create_connection", _FakeWebSocket)
    provider = GigaChatVoiceProvider(settings=_settings())

    audio = provider.synthesize("Проверка")

    assert audio.content_type == "audio/wav"
    assert audio.data.startswith(b"RIFF")
    with wave.open(__import__("io").BytesIO(audio.data), "rb") as wav:
        assert wav.getframerate() == 24000
        assert wav.getnchannels() == 1
        assert wav.readframes(2) == pcm
    request = _FakeWebSocket.sent[0]
    assert request["model"] == "GigaChat/SaluteSpeech"
    assert request["response"]["audio"]["output"]["voice"] == "Mer-Operator"
    assert request["response"]["input"][0]["content"][0]["text"] == "Проверка"


def test_synthesize_raises_on_error_event(monkeypatch: pytest.MonkeyPatch) -> None:
    _FakeWebSocket.events = [json.dumps({"type": "error", "error": "boom"})]
    _FakeWebSocket.sent = []
    monkeypatch.setattr(gigachat_voice.websocket, "create_connection", _FakeWebSocket)
    provider = GigaChatVoiceProvider(settings=_settings())

    with pytest.raises(VoiceProviderError):
        provider.synthesize("Проверка")


@pytest.mark.parametrize(
    ("extension", "mime", "ffmpeg_args"),
    [
        ("webm", "audio/webm", ["-c:a", "libopus", "-b:a", "32k", "-f", "webm"]),
        ("m4a", "audio/mp4", ["-c:a", "aac", "-b:a", "48k", "-f", "ipod"]),
    ],
)
def test_transcribe_converts_browser_formats_to_wav(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: object,
    extension: str,
    mime: str,
    ffmpeg_args: list[str],
) -> None:
    """Chrome sends WebM and Safari sends MP4; GigaASR accepts WAV."""
    _FakeHttpClient.calls = []
    monkeypatch.setattr(gigachat_voice.httpx, "Client", _FakeHttpClient)

    wav_buffer = io.BytesIO()
    with wave.open(wav_buffer, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(16000)
        wav.writeframes(b"\x00\x00" * 1600)

    source = tmp_path / "question.wav"  # type: ignore[operator]
    target = tmp_path / f"question.{extension}"  # type: ignore[operator]
    source.write_bytes(wav_buffer.getvalue())
    subprocess.run(
        [imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-i", str(source), *ffmpeg_args, str(target)],
        check=True,
        capture_output=True,
    )

    provider = GigaChatVoiceProvider(settings=_settings())
    provider.transcribe(target.read_bytes(), content_type=mime, filename=f"question.{extension}")

    uploaded = _FakeHttpClient.calls[0]["files"]["file"]
    assert uploaded[0] == "question.wav"
    assert uploaded[2] == "audio/wav"
    assert uploaded[1].startswith(b"RIFF")


def test_split_tts_text_keeps_chunks_small_and_complete() -> None:
    text = "Первое предложение. Второе предложение. Третье предложение."
    chunks = _split_tts_text(text, 30)

    assert len(chunks) >= 2
    assert all(len(chunk) <= 30 for chunk in chunks)
    assert " ".join(chunks) == text


def test_synthesize_splits_long_text_into_multiple_requests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _FakeWebSocket.sent = []
    delta = base64.b64encode(b"\x01\x00").decode()
    _FakeWebSocket.events = [
        json.dumps({"type": "response.output_audio.delta", "delta": delta}),
        json.dumps({"type": "response.done", "response": {"status": "completed"}}),
    ] * 5
    monkeypatch.setattr(gigachat_voice.websocket, "create_connection", _FakeWebSocket)
    provider = GigaChatVoiceProvider(settings=_settings(tts_chunk_chars=30))

    audio = provider.synthesize("Первое предложение. Второе предложение. Третье предложение.")

    assert len(_FakeWebSocket.sent) >= 2
    assert audio.content_type == "audio/wav"
    assert audio.data.startswith(b"RIFF")


def test_synthesize_falls_back_to_smaller_chunks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    def fake_pcm(self: GigaChatVoiceProvider, text: str, *, voice: str | None = None) -> bytes:
        calls.append(text)
        if len(text) > 50:
            raise gigachat_voice.VoiceProviderError("upstream failure")
        return b"\x02\x00"

    monkeypatch.setattr(GigaChatVoiceProvider, "_synthesize_pcm", fake_pcm)
    provider = GigaChatVoiceProvider(settings=_settings(tts_chunk_chars=200))

    audio = provider.synthesize("Первое предложение. Второе предложение. Третье предложение.")

    assert audio.data.startswith(b"RIFF")
    assert "Первое предложение." in calls
    assert "Второе предложение." in calls
