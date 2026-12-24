"""GigaChat Speech adapter tests (no network)."""

from __future__ import annotations

import base64
import json
import wave

import pytest

from packages.voice.base import VoiceProviderError, VoiceUnavailable
from packages.voice import gigachat as gigachat_voice
from packages.voice.gigachat import GigaChatVoiceProvider, GigaChatVoiceSettings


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

    text = provider.transcribe(b"audio", content_type="audio/webm", filename="question.webm")

    assert text == "Привет, как дела?"
    call = _FakeHttpClient.calls[0]
    assert call["url"] == "https://foundation-models.api.cloud.ru/v1/audio/transcriptions"
    assert call["data"]["model"] == "GigaChat/GigaASR"
    assert call["data"]["language"] == "ru"
    assert call["files"] == {"file": ("question.webm", b"audio", "audio/webm")}
    assert call["headers"]["Authorization"] == "Bearer test-token"


def test_transcribe_handles_json_response(monkeypatch: pytest.MonkeyPatch) -> None:
    class JsonClient(_FakeHttpClient):
        def post(self, url: str, **kwargs: object) -> _FakeResponse:
            return _FakeResponse(content_type="application/json")

    monkeypatch.setattr(gigachat_voice.httpx, "Client", JsonClient)
    provider = GigaChatVoiceProvider(settings=_settings())

    assert provider.transcribe(b"audio", content_type="audio/webm") == "Привет, как дела?"


def test_transcribe_raises_voice_error_on_http_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    class BadClient(_FakeHttpClient):
        def post(self, url: str, **kwargs: object) -> _FakeResponse:
            return _FakeResponse(status_code=400)

    monkeypatch.setattr(gigachat_voice.httpx, "Client", BadClient)
    provider = GigaChatVoiceProvider(settings=_settings())

    with pytest.raises(VoiceProviderError):
        provider.transcribe(b"audio", content_type="audio/webm")


def test_transcribe_rejects_too_large_audio_before_network(monkeypatch: pytest.MonkeyPatch) -> None:
    _FakeHttpClient.calls = []
    monkeypatch.setattr(gigachat_voice.httpx, "Client", _FakeHttpClient)
    provider = GigaChatVoiceProvider(settings=_settings())

    with pytest.raises(VoiceUnavailable):
        provider.transcribe(b"x" * 2048, content_type="audio/webm")
    assert _FakeHttpClient.calls == []


def test_empty_audio_is_not_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    _FakeHttpClient.calls = []
    monkeypatch.setattr(gigachat_voice.httpx, "Client", _FakeHttpClient)
    provider = GigaChatVoiceProvider(settings=_settings())

    assert provider.transcribe(b"", content_type="audio/webm") == ""
    assert _FakeHttpClient.calls == []


def test_missing_token_makes_provider_unavailable() -> None:
    provider = GigaChatVoiceProvider(settings=_settings(token=""))
    assert provider.available is False
    with pytest.raises(VoiceUnavailable):
        provider.transcribe(b"audio", content_type="audio/webm")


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
