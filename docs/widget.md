# Виджет чата (встраиваемый)

Плавающий Vue 3-виджет для сайта: кнопка в углу → диалог с RAG-API.

## Быстрый старт (Docker)

```bash
./scripts/docker-frontend.sh
# открыть http://localhost:8080/
```

Демо-страница: `sample-site/index.html` (отдаётся nginx).  
Запросы `/v1/*` и `/health` проксируются на сервис `api` — same-origin, cookies сессии работают без CORS.

## Быстрый старт (локально, без Docker frontend)

Нужен запущенный API (`./scripts/dev-api.sh` или `./scripts/docker-up.sh`):

```bash
./scripts/serve-demo.sh
# → http://localhost:8080/
```

Скрипт соберёт виджет при необходимости и поднимет мини-сервер с прокси `/v1` → `:8000`.

## Сборка артефактов

```bash
cd apps/widget
npm install
npm run build
# → dist/sputnik.js
# → dist/sputnik.css
```

## Встраивание на сайт

```html
<link rel="stylesheet" href="https://your.cdn/widget/sputnik.css" />
<script src="https://your.cdn/widget/sputnik.js" defer></script>
<sputnik-widget></sputnik-widget>
```

| Атрибут | По умолчанию | Описание |
|---------|--------------|----------|
| `api-url` | `""` (= `window.location.origin`) | Базовый URL API без слэша в конце |
| `title` | «Спутник» | Заголовок, пока не загрузился `GET /v1/widget/config`. Название и описание шапки задаются в заявке и правятся во вкладке «Виджет» |
| `placeholder` | … | Placeholder поля ввода |

Программный mount:

```js
window.ParkinsonChatWidget.mount(document.querySelector('#chat'), {
  apiUrl: 'https://api.example.com',
})
```

## Локальная разработка

```bash
./scripts/dev-api.sh          # API :8000
./scripts/dev-widget.sh       # Vite :5173, VITE_API_URL → API
```

В dev пустой `api-url` подменяется на `http://localhost:8000` (см. `FloatingChat.vue`).

## Архитектура

- Entry prod: `src/embed.ts` → IIFE `sputnik.js`
- Entry dev: `src/main.ts` + `index.html`
- UI: `src/components/FloatingChat.vue`
- API: `POST /v1/chat` (`stream: false`), `GET /v1/session`, заголовок `X-Session-Id`
- Идентификатор диалога хранится в `localStorage` (`sputnik_session`). После обновления страницы виджет забирает реплики через `GET /v1/session`. Сервер пишет переписку в SQLite без срока давности.
- «Очистить» выпускает новый идентификатор и начинает пустой диалог. Прежняя переписка остаётся во вкладке «Сессии» кабинета организации.

## Голос

Голосовой ввод и озвучивание ответов включаются чекбоксом во вкладке «Виджет»
кабинета организации (`widget_settings.voice_enabled`, по умолчанию выключено).
Публичный `GET /v1/widget/config` отдаёт `voice_enabled` и `voice_available`;
если на сервере нет ключа речевого провайдера, чекбокс недоступен, а кнопки в
виджете не показываются.

Как это работает:

- **Ввод.** Клик по микрофону слева от «Отправить» запускает запись, повторный
  клик останавливает. Иконка пульсирует по уровню звука. Запись уходит на
  `POST /v1/voice/transcribe` (multipart, поле `file`), распознанный текст
  подставляется в поле ввода — его можно проверить и исправить. Автоотправки
  нет. При отказе в доступе к микрофону текстовый ввод продолжает работать.
- **Вывод.** Ответ на голосовой вопрос озвучивается автоматически: текст
  очищается от markdown и цитат, уходит на `POST /v1/voice/synthesize` и
  проигрывается. Слева от микрофона появляется кнопка stop/play. Во время
  воспроизведения stop пульсирует; stop прерывает звук и меняет иконку на play,
  play повторяет текст с начала. Кнопка доступна для последнего ответа любого
  вопроса; автоматически озвучиваются только ответы на голосовые вопросы.
  Новый вопрос, очистка чата и закрытие виджета останавливают озвучку.
- **Длинные ответы** делятся на фрагменты до 3500 символов и озвучиваются
  последовательно.

Микрофон доступен только в secure context: по HTTPS или на `localhost`. При
локальном запуске по `http://<slug>.spootnik.local:8080` Firefox и Chrome не
отдают `navigator.mediaDevices`, и кнопка микрофона остается недоступной. Для
локальной отладки в Firefox можно временно включить
`media.devices.insecure.enabled` и `media.getusermedia.insecure.enabled`
(`about:config` или `user.js` профиля); это ослабляет правило для всего профиля,
поэтому после проверки настройки стоит убрать.

Провайдер: `GIGACHAT_SPEECH_TOKEN` из Cloud.ru Foundation Models; контракты
приведены в `docs/speech.md`. По умолчанию STT — `GigaChat/GigaASR` (HTTP), TTS —
`GigaChat/SaluteSpeech` (WebSocket), голос `Mer-Operator`. Провайдер меняется
через `VOICE_PROVIDER` и `packages/voice`: виджет и контракт чата не зависят от
вендора.

Запись из браузера приходит в WebM (Chrome) или MP4 (Safari). GigaASR эти
контейнеры не принимает, поэтому сервер конвертирует их в WAV 16 кГц через
`imageio-ffmpeg` перед отправкой (поддерживаются wav, mp3, flac, ogg/opus).
Конвертация идёт в памяти, аудио не пишется на диск.

Аудио не сохраняется на диск и не попадает в историю: в переписку записывается
только распознанный текст. Синтезируется уже существующий текст ответа. Ключи
задаются только в окружении, не в админке и не в репозитории.
