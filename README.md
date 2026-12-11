# Oracool — ИИ-ассистент по болезни Паркинсона

Информационный RAG-ассистент с плавающим чатом на сайте. Ответы опираются на базу знаний, а не на «память» модели. **Не заменяет консультацию врача.**

Стек: FastAPI · LangChain · GigaChat · ChromaDB · Vue 3.

---

## Развёртывание (Docker)

### Требования

- Docker + Docker Compose v2+
- Ключ авторизации GigaChat (`GIGACHAT_AUTHORIZATION_KEY` из [GigaChat Studio](https://developers.sber.ru/docs/ru/gigachat/api/reference/rest/gigachat-api))
- Нормализованные тексты базы знаний в `data/knowledge/` (`.txt`)

> Сырые исходники (`data/knowledge_sources/`) **не хранятся в git**. Положите PDF/DOCX/XLSX локально и сконвертируйте, либо используйте уже подготовленные `.txt` в `data/knowledge/`.

### 1. Клонирование и окружение

```bash
git clone <url-репозитория> oracool
cd oracool

cp .env.example .env
# Заполните GIGACHAT_AUTHORIZATION_KEY в .env
```

### 2. Сертификаты НУЦ (SSL для GigaChat)

```bash
./scripts/setup-gigachat-certs.sh
```

### 3. Запуск API

```bash
./scripts/docker-up.sh
# API: http://localhost:8000
# Health: curl -s http://localhost:8000/health
```

### 4. Индексация базы знаний

Нужно при первом запуске и после обновления файлов в `data/knowledge/`:

```bash
./scripts/docker-ingest.sh
curl -s http://localhost:8000/v1/knowledge/status | python3 -m json.tool
```

Проверка ответа:

```bash
./scripts/ask.sh "Что такое болезнь Паркинсона?"
```

### 5. Демо-сайт с виджетом

```bash
./scripts/docker-frontend.sh
# → http://localhost:8080/
```

| Сервис | URL |
|--------|-----|
| API | http://localhost:8000 |
| Swagger | http://localhost:8000/docs |
| Демо + виджет | http://localhost:8080 |

Остановка:

```bash
docker compose --profile frontend down
```

Чеклист VPS: [`docs/server-setup.md`](docs/server-setup.md) · скрипт: `./scripts/setup-server.sh`

---

## База знаний

| Путь | В git | Назначение |
|------|-------|------------|
| `data/knowledge_sources/` | нет | Сырые PDF/DOCX/XLSX/… |
| `data/knowledge/` | да (нормализованные `.txt`) | Вход для ingest |
| `data/chroma/` | нет | Векторный индекс (volume) |

Если есть только сырые файлы:

```bash
# локально (venv) или через Docker-контейнер api
./scripts/convert-sources.sh
./scripts/docker-ingest.sh
```

Подробнее: [`data/knowledge_sources/README.md`](data/knowledge_sources/README.md).

Загрузка, конвертация и импорт доступны в кабинете организации `http://<slug>:8080/admin/`. Консоль оператора — `http://spootnik.local:8080/console/` (`ADMIN_USERNAME` / `ADMIN_PASSWORD`) — см. [`docs/admin.md`](docs/admin.md).

---

## Встраивание виджета

```html
<link rel="stylesheet" href="https://mycompany.spootnik.ru/widget/sputnik.css" />
<script src="https://mycompany.spootnik.ru/widget/sputnik.js" defer></script>
<sputnik-widget></sputnik-widget>
```

Пустой `api-url` = same origin (удобно за nginx-прокси к API). Иначе:

```html
<sputnik-widget></sputnik-widget>
```

---

## Локальная разработка (без Docker API)

```bash
./scripts/setup-local-env.sh
./scripts/setup-venv.sh
./scripts/setup-gigachat-certs.sh
export PYTHONPATH="$(pwd)"
./scripts/ingest.sh --source ./data/knowledge
./scripts/dev-api.sh
```

Виджет (Vite):

```bash
./scripts/dev-widget.sh          # http://localhost:5173
# или демо с прокси:
./scripts/serve-demo.sh          # http://localhost:8080
```

---

## Документация

| Файл | Содержание |
|------|------------|
| [`docs/docker.md`](docs/docker.md) | Compose, volumes, типичные проблемы |
| [`docs/prod-data-sync.md`](docs/prod-data-sync.md) | Снимок прод-данных и раскатка на локалку |
| [`docs/widget.md`](docs/widget.md) | Сборка и встраивание виджета |
| [`docs/api-testing.md`](docs/api-testing.md) | curl / pytest, авторизация GigaChat |
| [`docs/admin.md`](docs/admin.md) | Админка базы знаний: настройка, API, безопасность |
| [`docs/cmp7-answer-trace.md`](docs/cmp7-answer-trace.md) | CMP-7: JSON-трассировка ответов, админка и агентский аудит |
| [`docs/chunking.md`](docs/chunking.md) | Нормализация текста и sentence-aware чанкинг Базы Знаний |
| [`docs/security-audit-plan-2026-12-09.md`](docs/security-audit-plan-2026-12-09.md) | Повторный аудит безопасности, план на два этапа и раздел 152-ФЗ |
| [`docs/multitenancy.md`](docs/multitenancy.md) | Организации, поддомены, изоляция данных |
| [`docs/care-architecture.md`](docs/care-architecture.md) | «Забота»: L1/L2, карточка, планировщик, MAX Bot API, SMS, mock |
| [`docs/care-user-accounts.md`](docs/care-user-accounts.md) | Архив: почему отказались от Telegram и пользовательских аккаунтов MAX |
| [`docs/care-consent.md`](docs/care-consent.md) | Черновик согласия на обработку ПДн и сообщения в MAX/SMS |
| [`docs/vk-bot-plan.md`](docs/vk-bot-plan.md) | План подключения VK-бота: Callback API, Long Poll, messages.send, привязка |
| [`docs/sandbox-onboarding.md`](docs/sandbox-onboarding.md) | Онбординг и песочница `ognivo` |
| [`config/default_system_prompt.md`](config/default_system_prompt.md) | Нейтральный промпт новой организации |

---

## Архитектура (кратко)

```
apps/api          — FastAPI (chat, session, health, admin)
apps/widget       — Vue-виджет (IIFE для встраивания) + nginx
apps/admin        — Vue-админка базы знаний (/admin/)
packages/*        — RAG, knowledge, ETL, GigaChat, security
config/           — системный промпт, CA-сертификаты
data/knowledge/   — тексты для индексации
sample-site/      — минимальная HTML-демо
scripts/          — setup, docker, ingest, тесты
```
