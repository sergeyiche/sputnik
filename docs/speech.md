> **В «Спутнике»** эти примеры реализованы в `packages/voice/gigachat.py`:
> STT — `POST /v1/audio/transcriptions`, TTS — WebSocket `/v1/realtime`.
> Включается переменной `GIGACHAT_SPEECH_TOKEN` (алиас `GIGACHAT_ASR_TOKEN`),
> ключ — Foundation Models API Key Secret. См. `docs/widget.md`, раздел «Голос».
> Не используйте для речи `SPUTNIK_AGENT_TOKEN`: это ключ агентского API,
> Foundation Models отвечает на него `invalid api key secret`.
> Браузерные WebM/MP4 нормализуются в WAV перед GigaASR (GigaASR принимает
> wav, mp3, flac, ogg/opus); это делает `packages/voice/gigachat.py`.

GigaASR

`
import os
import requests

api_key = os.environ["API_KEY"]
url = "https://foundation-models.api.cloud.ru/v1/audio/transcriptions"
files = {
  'file': ('audio.mp3', open('audio.mp3','rb'), 'audio/mp3')
}

payload = {
    "model": "GigaChat/GigaASR",
    "response_format": "text",
    "temperature": "0.5",
    "language": "ru"
}

headers = {
    "Authorization": f"Bearer {api_key}"
}

response = requests.post(
    url,
    headers=headers,
    data=payload,
    files=files
)

print(response.status_code)
print(response.text)

`



Sber SaluteSpeech Example

`
import base64
import json
import os
import wave

from websocket import create_connection

api_key = os.environ["API_KEY"]
url = "wss://foundation-models.api.cloud.ru/v1/realtime"

# Доступные голоса: Mer-Operator, Kaz-Lifelike, Tsb-Freespeech, Gli-Operator, Gli-Freespeech, Bab-Debate, Bab-Energetic, Bab-Freespeech, Tsb-Hesitating
voice = "Mer-Operator"

ws = create_connection(
    url,
    header=[f"Authorization: Bearer {api_key}"],
    suppress_origin=True,
    timeout=60,
)

audio = bytearray()

try:
    ws.send(json.dumps({
        "type": "response.create",
        "model": "GigaChat/SaluteSpeech",
        "response": {
            "output_modalities": ["audio"],
            "audio": {
                "output": {
                    "format": {"type": "audio/pcm", "rate": 24000},
                    "voice": voice,
                    "speed": 1.0
                }
            },
            "input": [
                {
                    "type": "message",
                    "role": "user",
                    "content": [
                        {"type": "input_text", "text": "Привет! Как написать хороший код?"}
                    ]
                }
            ]
        }
    }))

    while True:
        message = ws.recv()

        if not message:
            raise RuntimeError("Соединение закрыто до завершения генерации")

        event = json.loads(message)

        if event["type"] == "response.output_audio.delta":
            audio.extend(base64.b64decode(event["delta"]))
        elif event["type"] == "error":
            raise RuntimeError(event)
        elif event["type"] == "response.done":
            if event.get("response", {}).get("status") in {"failed", "cancelled", "incomplete"}:
                raise RuntimeError(event)

            break
finally:
    ws.close()

if not audio:
    raise RuntimeError("Сервер не вернул аудио")

with wave.open("speech.wav", "wb") as f:
    f.setnchannels(1)
    f.setsampwidth(2)
    f.setframerate(24000)
    f.writeframes(audio)

print("Аудио сохранено в speech.wav")
`