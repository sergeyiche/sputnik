# «Спутник» — правила репозитория

ИИ-ассистент для НКО: RAG поверх базы знаний. FastAPI · LangChain · GigaChat · ChromaDB · Vue 3.

Этот файл описывает **только продукт**. Роли, оргструктура и регламент компании — в `/www/orbita`.

## Как запускать

```bash
docker compose up -d          # API + зависимости
curl -s localhost:8000/health # проверка
pytest                        # тесты (tests/unit, tests/functional)
```

Маркеры pytest: `requires_gigachat` (нужен ключ и сеть), `requires_knowledge` (нужен проиндексированный Chroma).

## Ветки и коммиты

- ветка: `task/<ID>-<краткий-slug>`, где `<ID>` — идентификатор задачи в Paperclip (например, `CMP-9`);
- коммиты: conventional (`feat:`, `fix:`, `docs:`, `test:`);
- один PR — одна задача.

## Что нельзя

- трогать прод-данные и прод-базу (`parkinson.spootnik.online`);
- коммитить ключи, `.env`, сертификаты;
- менять медицинские формулировки в базе знаний без вычитки врачом;
- класть в базу знаний и промпты персональные данные благополучателей;
- менять версию промпта без замера «до/после».

## Оценка качества

- методика: `docs/assistant-testing.md` (рубрика 0–3, блокирующие критерии);
- измерительный стенд: `tests/eval/` (набор сценариев + `run_eval.py`).

Любое изменение, которое претендует на «стало лучше», подтверждается прогоном на стенде.

## Агентный разбор качества

- контракт платформы: `docs/agent-quality-ops.md` (инцидент, bundle, eval, proposal, доступ);
- плейбук DSH: `docs/agents/quality-incident.md`;
- схема bundle: `docs/schemas/quality-bundle.schema.json`.

Агент разбирает инцидент по плейбуку: ссылка или период → sessions/resolve → bundle → triage → кейс и baseline → минимальный фикс → eval до/после → proposal. Активация и одобрение остаются за человеком; прод-БД и человеческий support-cookie агенту недоступны.

## Процесс работы

Задачи — в Paperclip: https://crew.sputnik-orbita.ru
Контракт исполнителя, статусы и роли — `/www/orbita/workflow.md`
Продукты и владельцы — `/www/orbita/products.md`
