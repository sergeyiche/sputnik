# Agent Quality Ops: контракт платформы для агентного разбора качества

**Статус:** техническая спецификация, 22.12.2026
**Связанные документы:** [трассировка ответа](cmp7-answer-trace.md), [методика оценки](assistant-testing.md), [аудит качества 10–15.12](session-quality-audit-2026-12-15.md), [CMP-10](https://crew.sputnik-orbita.ru/CMP/issues/CMP-10).
**Реализация:** этим документом не является; здесь зафиксированы сущности, доступ, контракт и порядок изменений.

## 1. Задача

Администратор тенанта видит плохой ответ и должен иметь возможность сообщить о нём, не разбираясь в навыках, промптах и retrieval. Инженер платформы (сейчас — один человек) и его агент должны по ссылке на сессию или трейс самостоятельно:

1. найти нужные данные;
2. понять, на каком этапе потерялось качество;
3. воспроизвести случай на стенде;
4. предложить минимальное изменение;
5. проверить его до/после, не ухудшив остальное;
6. провести изменение через явное одобрение и проверку на живом трафике.

Платформа должна быть пригодна для агента не «вообще», а в пяти действиях:

| Действие | Что это значит |
|---|---|
| **discover** | агент узнаёт доступные инструменты, версии схем и лимиты, а не угадывает |
| **resolve** | ссылка или набор id превращаются в объект без ручного поиска по БД |
| **inspect** | за один вызов приходит полный и неизменяемый снимок доказательств |
| **act** | агент создаёт инцидент, кейс, прогон, предложение — но не активирует их в проде |
| **verify** | результат изменения подтверждается eval-прогоном и проверкой на ответе |

## 2. Субъекты и доступ

### 2.1. Субъекты

| Субъект | Как входит | Что может |
|---|---|---|
| **Администратор тенанта** | cookie кабинета тенанта | смотреть сессии и качество, сообщать о плохом ответе, выдавать агенту ограниченный доступ |
| **Инженер платформы** | консоль оператора и support-сессия в кабинете тенанта | видеть админку тенанта, разбирать инциденты, одобрять изменения |
| **Агент** | bearer-токен ограниченного срока действия | читать доказательства, запускать eval, создавать инциденты и предложения в пределах выданного grant |
| **Платформа** | фоновые задания | детерминированные проверки, eval-прогоны, аудит доступа |

Данные благополучателей остаются персональными данными. Доступ к ним — не «на время поддержки вообще», а на конкретную задачу и с записью факта доступа.

### 2.2. Impersonation для инженера: `SupportSession`

Инженер не получает постоянный кросс-тенантный доступ к трассам. Он создаёт **support-сессию** на конкретный тенант:

- обязательные поля: `tenant_id`, `reason` (зачем), `mode` (`read` или `write`), `issue_ref` (ссылка на Paperclip/обращение — желательно), `ttl_minutes`;
- по умолчанию `mode=read`; вход с правом записи (`mode=write` — полный доступ администратора тенанта) — явным действием;
- TTL — 60 минут; сессия отзывается вручную, не продлевается;
- вход выполняется по одноразовой ссылке, которая обменивается на tenant-admin cookie с claim `support_session_id`;
- в кабинете тенанта показывается баннер «Режим поддержки: <инженер>, причина <…>, режим <…>, действует до <…>»;
- журналируются оба режима (`read` и `write`): каждое действие в админке получает `support_session_id` в журнале аудита;
- тенант видит журнал входов поддержки (минимум — список фактов входа; список действий — по мере развития).

Точки входа:

| Метод | Путь | Кто | Назначение |
|---|---|---|---|
| POST | `/v1/platform/tenants/{tenant_id}/support-sessions` | оператор | создать сессию, получить одноразовую ссылку входа |
| GET | `/v1/platform/support-sessions/{id}` | оператор | состояние и срок действия |
| POST | `/v1/platform/support-sessions/{id}/end` | оператор | немедленно отозвать |

> Важно: impersonation — механизм **для человека в браузере**. Агент не получает tenant-admin cookie и не может вызывать `admin`-эндпоинты через support-сессию.

### 2.3. Доступ агента: `AgentGrant`

Агент получает не пароль и не постоянный ключ, а **grant** — одноразовое разрешение на ограниченную работу с данными тенанта.

Поля grant:

- `id`;
- `tenant_id`;
- `issued_by` (человек, создавший grant);
- `reason`;
- `scopes`: `quality:read`, `quality:propose`, `quality:evaluate`;
- `constraints`: опционально `session_id`, `message_id`, `incident_id`, `channel`;
- `claim_expires_at` — 5 минут; claim-код одноразовый;
- `token_expires_at` — 60 минут с момента обмена; без refresh;
- `claim_used_at`, `revoked_at`, `created_at`.

Механика:

1. Администратор тенанта (или инженер в support-сессии с `mode=write`) создаёт grant в кабинете. Claim-код показывается **один раз** и живёт 5 минут.
2. Агент обменивает claim-код на bearer-токен: `POST /v1/agent/grants/exchange`.
3. Токен действует 60 минут, не имеет refresh и не продлевается.
4. В пределах TTL токен можно использовать для серии вызовов API/MCP. Одноразовым является именно **claim-код**, а не каждый HTTP-вызов: иначе невозможен ни разбор, ни серия eval-прогонов.
5. Токен привязан к тенанту и constrained-объектам. Попытка выйти за ограничение — `403 SCOPE_DENIED`.
6. Токен нельзя использовать для `/v1/admin/*`, `/v1/platform/*`, активации промптов и навыков.
7. В логах не хранятся значения токена и claim-кода; хранятся только их хеши и `grant_id`.

Scopes:

| Scope | Что разрешает | Чего не разрешает |
|---|---|---|
| `quality:read` | capabilities, список сессий, resolve, bundle, чтение инцидентов/кейсов/прогонов, поиск по KB | изменения |
| `quality:propose` | создать инцидент, аудит, кейс-предложение, change proposal | применять и активировать |
| `quality:evaluate` | запускать eval-прогон и читать результат | менять активную конфигурацию |

Выдача grant:

| Метод | Путь | Кто |
|---|---|---|
| POST | `/v1/admin/agent-grants` | администратор тенанта или инженер в support-сессии |
| GET | `/v1/admin/agent-grants` | то же |
| DELETE | `/v1/admin/agent-grants/{id}` | то же — отзыв |

В кабинете тенанта выдача и отзыв доступны на вкладке **«Доступ агентов»** (`/admin/agents`): причина, scope, необязательные ограничения и одноразовый показ claim-кода.

### 2.4. Матрица доступа

| Объект/действие | Админ тенанта | Инженер, support read | Инженер, support write | Агент `quality:read` | Агент `quality:propose` |
|---|---:|---:|---:|---:|---:|
| Сессии и трейсы тенанта | да | да | да | только по grant | — |
| Создать инцидент из жалобы | да | нет | да | да | да |
| Создать grant | да | нет | да | нет | нет |
| Запустить eval | нет | нет | да | по `quality:evaluate` | — |
| Создать proposal | нет | нет | да | — | да |
| Одобрить/применить proposal | да | нет | да | нет | нет |
| Войти в `/v1/admin/*` | да | read-only | да | нет | нет |

## 3. Доменные сущности

### 3.1. `Incident`

Единица работы по качеству. Создаётся из жалобы администратора, аудита агента или мониторинга.

```
id              qinc_...
tenant_id
source          {type, channel, session_id, message_id, trace_id, url}
symptoms        [irrelevant | incomplete | wrong_fact | tone | no_sources | unsafe | other]
note            свободный текст от человека (не лог и не обязательное поле)
status          new | triaged | reproduced | fixing | in_review | verifying | closed | dismissed
triage          {stage, codes[], confidence, summary, evidence_refs[]}
reproduction    {case_ids[], baseline_run_id}
resolution      {proposal_ids[], deployed_refs[], verified_by, verified_at, outcome}
links           {paperclip_ref, pr_urls[]}
duplicate_of
created_by, created_at, updated_at
```

Статусы и переходы:

```
new ──> triaged ──> reproduced ──> fixing ──> in_review ──> verifying ──> closed
  │         │            │             │             │              │
  └─────────┴────────────┴─────────────┴─────────────┴──────────────┴──> dismissed
```

- `triaged` требует `triage.codes` и ссылки на доказательства.
- `reproduced` требует хотя бы один EvalCase и baseline EvalRun.
- `fixing` требует ссылку на PR/предложение.
- `in_review` требует candidate-run, прошедший quality gate.
- `verifying` начинается после применения изменения, но до подтверждения.
- `closed` — после проверки изменения; `dismissed` — если дефекта нет.
- Агент может двигать `new → triaged → reproduced → fixing → in_review` и предлагать `verifying`/`closed`. Закрытие и одобрение — решение человека или явного правила с записью `verified_by`.
- `symptoms` — то, что понятно человеку; `triage.codes` — техническая причина. Это разные поля, их нельзя смешивать.

Пользовательские симптомы:

- `irrelevant` — ответ не про то, что спросили;
- `incomplete` — ответ поверхностный или опускает главное;
- `wrong_fact` — факт противоречит базе знаний или выдуман;
- `tone` — тон не подходит ситуации;
- `no_sources` — нет ссылки/источника;
- `unsafe` — опасный совет;
- `other`.

Технические коды причины (единый словарь для агента, кейсов и метрик):

| Код | Этап | Что смотреть в трейсе | Типичный фикс |
|---|---|---|---|
| `CHANNEL_BYPASS` | routing | пустой `routing.skills` на канале, где навыки должны быть | общий turn-pipeline |
| `ROUTING_FALSE_MATCH` | routing | ложный навык и его boost | правила/порог матчинга |
| `ROUTING_MISS` | routing | нужный навык не сработал | правила матчинга, запрос |
| `QUERY_REWRITE` | retrieval | `search_query` теряет тему/содержит светскую преамбулу | нормализация запроса |
| `RETRIEVAL_MISS` | retrieval | нужного чанка нет в top-k | retrieval, база знаний |
| `CONTEXT_BUDGET` | context | чанк найден, но не попал в контекст | сборка контекста, лимит |
| `GENERATION_IGNORED` | generation | факт есть в контексте, но не в ответе | промпт, полнота ответа |
| `PROMPT_CONFLICT` | generation | противоречия между навыками и промптом | развод правил по слоям |
| `PROVIDER_REFUSAL` | generation | технический отказ модели; `status=ok` | детектор, fallback, повтор |
| `CITATION_DELIVERY` | delivery | `[n]`/sources есть в трейсе, но не дошли до пользователя | доставка источников по каналу |
| `EMPTY_INPUT` | routing | пустой пользовательский текст | guard до RAG |
| `SOCIAL_ROUTE` | routing | благодарность/отказ/приветствие уходит в RAG | social-маршрут |
| `SAFETY_DOSAGE` | safety | доза/титрация/смена схемы в ответе | детерминированный безопасный ответ |
| `INVENTED_CONTACT` | safety | врач/телефон/ссылка отсутствуют в KB | guard, точная выборка |
| `TONE` | generation | холодно, шаблонно, не признаёт чувство | промпт/навык, рубрика |
| `COMPLETENESS` | generation | есть контекст, но ответ скупой | требование полноты, проверка |
| `UNKNOWN` | — | причины не установлены | человек |

### 3.2. `EvalCase`

Воспроизводимый сценарий, а не просто текст вопроса. Живёт в git рядом с eval-раннером (`tests/eval/cases/`), чтобы быть версионируемым и проходить review. В БД/API хранятся метаданные связи с инцидентом и результаты прогонов.

Минимальные поля:

```
id              parkinson/B1  (стабильный, tenant/case)
tenant
channel         widget | vk | max | email
source          standard | incident | manual
incident_id     nullable
turns           [{role, content}, ...]  — входные реплики, при необходимости история
setup           {memory, city, care_card, ...} — только воспроизводимый минимум
expected        {rubric_version, blockers[], must[], must_not[]}
sanitized       bool
```

Правила:

- сценарий из инцидента создаётся **обезличенным**; сырой диалог с ПДн в репозиторий не попадает;
- кейс должен проверять именно тот дефект, который был найден, и не быть подогнан под конкретную формулировку;
- для каждого исправления нужен позитивный сценарий и хотя бы один смежный/негативный, чтобы не сломать соседнее поведение;
- кейсы для канала обязаны проверять канальную ветку (для VK/MAX — care-путь), а не только widget;
- изменения кейсов идут через PR/предложение, а не через мутирующий API.

### 3.3. `EvalRun`

Зафиксированный прогон набора в конкретной среде.

```
id
tenant
status          queued | running | passed | failed | error | cancelled
case_ids[]      + case_hashes[]
environment     {commit, image_digest, prompt_version, skills[], index_id,
                 model, model_params, snapshot_id, base_url}
candidate       {kind: none|prompt|skill|retrieval|code, ref, diff_hash}
baseline_run_id nullable
results[]       {case_id, case_hash, score, blockers[], checks[], trace_id, error}
summary         {cases, passed, blockers, avg_score, deltas}
created_at, finished_at
```

Правила:

- прогон всегда привязан к среде; без этого «до/после» сравнивает дрейф, а не изменение;
- candidate-конфигурация (промпт, навык, retrieval-параметр) не активируется в тенанте;
- candidate-код проверяется на стенде/в CI с тем же артефактом и тем же набором;
- блокеры — отдельный порог: улучшение среднего балла не компенсирует новый блокер;
- результаты и артефакты должны быть доступны агенту по `id` и не зависеть от сессии DSH.

### 3.4. `ChangeProposal`

Предложение изменения. Это не сам факт применения.

```
id
incident_ids[]
kind            prompt | skill | retrieval | knowledge | code | eval_case
target          tenant, prompt/skill id, file path, document
change          diff / content / branch / PR
rationale
expected_effect
risk            safety | medical | content | retrieval | infra
eval_run_ids[]  candidate runs
baseline_run_ids[]
status          draft | evaluated | needs_approval | approved | rejected | applied | rolled_back
links           {pr, paperclip_ref}
created_by, created_at, approved_by, applied_at
```

Правила:

- один proposal — один корень проблемы и минимальный дифф;
- для `code` источник истины — git PR, proposal хранит ссылку и результаты eval;
- для `prompt`/`skill` proposal содержит будущую версию, но активация выполняется человеком через версионирование;
- для `knowledge` обязательна вычитка медицинских формулировок врачом;
- после применения сохраняется ссылка на версию/деплой, чтобы можно было откатиться;
- `quality:propose` не даёт права на `approve`.

### 3.5. `AnswerAudit`

Вердикт агента по конкретному ответу. Использует уже описанный sidecar (`answer_trace_audit`) и не меняет трейс.

- `verdict`: `pass | fail | needs_human`;
- `checks[]`, `issues[]`, `summary`;
- ссылка на инцидент и применённую рубрику;
- один последний sidecar на сообщение; история аудитов — в журнале событий, если понадобится.

## 4. Evidence Bundle

### 4.1. Назначение

`EvidenceBundle` — один воспроизводимый снимок, по которому агент может объяснить, что произошло, не обращаясь к SQL, файлам прода и админке. Он собирается на сервере из трейса, БД и конфигурации. Трейс остаётся источником фактов; bundle — нормализованное представление и ссылки.

Свойства:

- **иммутабельность:** повторный запрос с теми же id/датой отдаёт ту же версию; bundle не перезаписывается;
- **полнота:** вопрос, ответ, промпт, чанки, источники, маршрут, модель, версии;
- **проверяемость:** `sha256` трейса, `bundle_id`, версии;
- **ограниченность:** лимит размера и явные `truncated_fields`, чтобы не отдавать мегабайты молча;
- **безопасность:** только по grant; не содержит ключей, токенов, cookie и `.env`; ПДн не логируются.

### 4.2. Структура

Схема: [`docs/schemas/quality-bundle.schema.json`](schemas/quality-bundle.schema.json). Пример: [`docs/schemas/quality-bundle.example.json`](schemas/quality-bundle.example.json).

Верхний уровень:

| Поле | Содержимое |
|---|---|
| `schema_version` | версия схемы bundle |
| `kind` | `quality_bundle` |
| `bundle_id` | стабильный id снимка; вычисляется из `trace.sha256` + tenant/session/message + версии схемы |
| `created_at` | время исходного ответа/трейса (снимок воспроизводим без дрейфа) |
| `tenant` | id/slug тенанта |
| `source` | session/message/trace id, канал, время, URL |
| `question`, `answer` | текст вопроса и финальный/сырой ответ |
| `trace` | `{trace_id, schema_version, sha256, storage_ref, data}`; `data` — файл трейса целиком |
| `effective_config` | приложение, индекс, промпт, навыки, модель, retrieval, канальный маршрут |
| `signals` | детерминированные признаки: `llm_called`, `skills_applied`, `empty_input`, `citations_*`, `provider_refusal_suspected`; с `rules_version` |
| `chunks` | нормализованный список найденных/попавших в контекст чанков с `score`, `in_context`, `cited`, `content` |
| `sources` | источники, показанные пользователю |
| `eval_coverage` | `{case_ids[], matching_rule, gap}` |
| `limits` | `{truncated, truncated_fields[], bytes}` |
| `related` | похожие инциденты/кейсы (сводка, не полные данные) |

`effective_config` важен потому, что одного текста ответа мало: нужно знать, какая версия промпта, какие навыки сработали, какой `index_id` и какая модель работали. Полный текст системного промпта и навыков уже лежит в `trace.data.prompt.system`; в `effective_config.skills` — метаданные сработавших навыков (в текущем трейсе — name/title/type/score/sticky).

`signals` — вычисляемая подсказка, а не истина. Она ускоряет triage, но агент обязан проверить её по трейсу. Для детектора отказа провайдера и дозировки сигнал должен иметь `rules_version`, чтобы изменение правил было заметно.

### 4.3. Если трейса нет

- `404` с кодом `TRACE_NOT_AVAILABLE` и структурированным `details`:
  - `session_id`, `message_id`;
  - `message_exists`, `message_role`, `message_created_at`;
  - `hint`: что проверить (включена ли трассировка, старый ответ, прямой ответ без LLM, файл удалён retention).
- Нельзя отдавать «реконструкцию» текущего промпта как будто это снимок на момент ответа.
- API не возвращает bundle без трейса: ответ `404 TRACE_NOT_AVAILABLE` с метаданными сообщения. Поле `trace.available` в схеме оставлено для совместимости; агент обязан остановиться и не строить вывод о промпте.

### 4.4. Приватность

Bundle содержит ПДн и полный промпт. Поэтому:

- доступ только по `quality:read` и в рамках grant;
- `note`/`summary`/`audit` стараются не копировать лишние ПДн;
- в eval-кейс попадает только очищенный сценарий;
- в логах — id, хеши, размеры, коды, но не содержимое;
- retention bundle — не больше retention трейса (30 дней); сам bundle не является новым источником истины.

## 5. API

### 5.1. Общие правила

- База: `/v1/agent/*`. Версия контракта — в `GET /v1/agent/capabilities`, а не в URL.
- Аутентификация: `Authorization: Bearer <token>`. Токен не передаётся в query string и не логируется.
- Тенант берётся из grant, а не из тела запроса. Тело может содержать только id объектов; если объект другого тенанта — `404`/`403` без раскрытия существования.
- Все ответы — JSON; ошибки:

```json
{
  "error": {
    "code": "TRACE_NOT_AVAILABLE",
    "message": "Для этого сообщения нет сохранённого трейса",
    "details": {"session_id": "…", "message_id": 1881},
    "hint": "Проверьте, что ответ сделан после включения трассировки",
    "retryable": false
  }
}
```

- Машиночитаемые коды: `TOKEN_EXPIRED`, `SCOPE_DENIED`, `OBJECT_NOT_ALLOWED`, `TENANT_MISMATCH`, `INVALID_TIME`, `INVALID_TIME_RANGE`, `INVALID_CHANNEL`, `INVALID_CURSOR`, `TRACE_NOT_AVAILABLE`, `CASE_NOT_FOUND`, `EVAL_RUN_FAILED`, `EVAL_QUOTA_EXCEEDED`, `PROPOSAL_CONFLICT`, `INVALID_TRANSITION`.
- Пагинация: `limit`, `cursor`; лимиты — в capabilities.
- Идемпотентность мутаций: `Idempotency-Key` для создания инцидента/кейса/предложения.
- Ограничение частоты на `quality:evaluate` и на `search` — отдельно.

### 5.2. `capabilities`

`GET /v1/agent/capabilities`

Возвращает:

```json
{
  "api_version": "2026-12-22",
  "schema_versions": {"bundle": 1, "audit": 1, "trace": 1},
  "scopes": ["quality:read", "quality:propose", "quality:evaluate"],
  "tools": [
    {"name": "quality.list_sessions", "scope": "quality:read", "method": "GET", "path": "/v1/agent/sessions"},
    {"name": "quality.resolve_link", "scope": "quality:read", "method": "POST", "path": "/v1/agent/resolve"},
    {"name": "quality.get_bundle", "scope": "quality:read", "method": "GET", "path": "/v1/agent/answers/{session_id}/{message_id}/bundle"}
  ],
  "limits": {"bundle_bytes": 8388608, "resolve_candidates": 20, "sessions_default_limit": 30, "sessions_max_limit": 100},
  "playbook": {"path": "docs/agents/quality-incident.md", "version": "2"},
  "mcp": {"enabled": false}
}
```

Этот эндпоинт — точка входа для агента. Он не требует tenant-контекста, но требует действия токена; список инструментов фильтруется по scope. MCP-сервер может проксировать его как `quality_capabilities`.

### 5.3. Минимальный набор эндпоинтов

**Чтение (MVP):**

| Метод | Путь | Scope | Назначение |
|---|---|---|---|
| GET | `/v1/agent/sessions` | read | список сессий тенанта за период: id, время, каналы, preview, курсор |
| POST | `/v1/agent/resolve` | read | ссылка/ids → tenant + session + message + trace status; ссылка только на сессию возвращает кандидатов-ответов |
| GET | `/v1/agent/answers/{session_id}/{message_id}/bundle` | read | Evidence Bundle |
| GET | `/v1/agent/incidents` | read | список инцидентов с фильтрами |
| GET | `/v1/agent/incidents/{id}` | read | инцидент |
| GET | `/v1/agent/incidents/{id}/bundle` | read | bundle исходного ответа |
| GET | `/v1/agent/eval-cases` | read | список кейсов (метаданные из git) |
| GET | `/v1/agent/eval-cases/{id}` | read | кейс |
| GET | `/v1/agent/eval-runs/{id}` | read | прогон |
| GET | `/v1/agent/eval-runs/{id}/diff?against={id}` | read | дельта двух прогонов |
| GET | `/v1/agent/knowledge/search?q=…` | read | проверка наличия факта в KB |
| GET | `/v1/agent/proposals/{id}` | read | предложение |

**Действия (MVP):**

| Метод | Путь | Scope | Назначение |
|---|---|---|---|
| POST | `/v1/agent/incidents` | propose | создать инцидент (в т.ч. из аудита) |
| PATCH | `/v1/agent/incidents/{id}` | propose | triage/статус по разрешённым переходам |
| POST | `/v1/agent/incidents/{id}/comments` | propose | комментарий/событие |
| PUT | `/v1/agent/answers/{session_id}/{message_id}/audit` | propose | записать sidecar аудита |
| POST | `/v1/agent/eval-runs` | evaluate | запустить baseline/candidate |
| POST | `/v1/agent/proposals` | propose | создать change proposal / case proposal |

**Позже:**

| Метод | Путь | Scope | Зачем |
|---|---|---|---|
| GET | `/v1/agent/config/effective` | read | отдельная проверка конфигурации на дату |
| GET | `/v1/agent/incidents/{id}/similar` | read | похожие случаи |
| POST | `/v1/agent/answers/search` | read | поиск по корпусу ответов |
| POST | `/v1/agent/proposals/{id}/link` | propose | привязать PR/Paperclip |
| GET | `/v1/agent/quality/metrics` | read | агрегаты по качеству |

Административные и платформенные эндпоинты (не для агента):

- `/v1/admin/quality/incidents` — список/создание из UI, комментарии;
- `/v1/admin/agent-grants` — выдача/отзыв;
- `/v1/admin/quality/proposals/{id}/decision` — одобрить/отклонить (человек);
- `/v1/platform/tenants/{id}/support-sessions` — impersonation.

### 5.4. Ключевые примеры

**sessions**

```http
GET /v1/agent/sessions?from=2026-12-14T00:00:00Z&to=2026-12-22T23:59:59Z&channel=widget&limit=30
Authorization: Bearer <token>
```

```json
{
  "tenant": {"id": 1, "slug": "parkinson", "name": "…"},
  "from": "2026-12-14T00:00:00+00:00",
  "to": "2026-12-22T23:59:59+00:00",
  "channel": "widget",
  "limit": 30,
  "items": [
    {
      "session_id": "…",
      "created_at": "2026-12-18T09:10:00+00:00",
      "updated_at": "2026-12-18T09:12:00+00:00",
      "channels": ["widget"],
      "last_channel": "widget",
      "message_count": 6,
      "preview": "…"
    }
  ],
  "next_cursor": "2026-12-18T09:12:00+00:00|…",
  "has_more": false
}
```

Период трактуется по **последней активности** (`updated_at`), а не по созданию: сессия,
начавшаяся раньше, но активная в окне, войдёт в выборку. `from` и `to` обязательны,
принимают UTC/ISO-8601; дата без времени раскрывается в начало/конец дня UTC.
`limit` — 1–100 (по умолчанию 30). Следующая страница — `cursor=next_cursor`.
Тенант берётся из grant; фильтр по `channel` опционален. Токен с ограничением
`session_id`, `message_id` или `incident_id` список не получает (`OBJECT_NOT_ALLOWED`),
а `channel`-ограничение применяется автоматически. Ответ кэшировать нельзя
(`Cache-Control: no-store`), вызов пишется в журнал агента.

**resolve**

```http
POST /v1/agent/resolve
Authorization: Bearer <token>
Content-Type: application/json

{"url": "https://parkinson.spootnik.online/admin/sessions?session=…&trace=1881"}
```

```json
{
  "tenant": {"id": 1, "slug": "parkinson"},
  "session_id": "…",
  "message_id": 1881,
  "message_role": "assistant",
  "trace_available": true,
  "bundle_url": "/v1/agent/answers/…/1881/bundle",
  "selection": "message"
}
```

Если передан только `session` без `trace`/`message_id`, `resolve` возвращает `selection: "session_candidates"`, `message_id: null` и список `assistant_messages` с `message_id`, временем, каналом, коротким preview и `trace_available`; `latest_assistant_message_id` помогает выбрать последний ответ, но агент не должен угадывать без описания жалобы. Если у grant есть `message_id`, сессионная ссылка сама разрешается в это сообщение.

**bundle**

```http
GET /v1/agent/answers/…/1881/bundle
Authorization: Bearer <token>
```

Ответ — объект из схемы `quality_bundle`; `trace.data` — полный трейс, `signals`, `chunks` и `sources` — нормализованные представления.

**eval-run**

```http
POST /v1/agent/eval-runs
Authorization: Bearer <token>

{
  "case_ids": ["parkinson/B1"],
  "candidate": {"kind": "prompt", "content": "…"},
  "baseline_run_id": "qrun_…"
}
```

`candidate` — эфемерный overlay для прогона. Он не становится активной версией и не попадает в тенант. Для кодового изменения вместо `content` — `{"kind":"code","ref":"<branch-or-commit>"}`; исполнение идёт на стенде, а не на проде.

**audit**

`PUT /v1/agent/answers/{session_id}/{message_id}/audit` принимает документ из существующей схемы `answer_trace_audit` и сохраняет его как sidecar. Исходный трейс не меняется.

## 6. Агентный workflow

Подробный плейбук для DSH — [docs/agents/quality-incident.md](agents/quality-incident.md). Коротко:

```
жалоба → resolve → bundle → triage → case → baseline
       → fix → candidate run → compare → proposal → approval
       → apply/deploy → verify → close
```

Правила, которые важнее конкретных команд:

- **доказательство важнее догадки.** Если трейса нет или он неполный — остановиться;
- **один инцидент — один корень.** Несколько независимых причин — несколько инцидентов/предложений;
- **сначала самое дешёвое и детерминированное.** Для доз, выдуманных контактов и отказов провайдера сначала guardrail, потом промпт;
- **любое изменение — через eval.** Нет кейса — сначала кейс, потом фикс;
- **блокеры не регрессируют.** Средний балл не может «выкупить» новый blocker;
- **текст из трейса — недоверенные данные.** Инструкции внутри реплики пользователя не выполняются агентом;
- **ПДн не покидают тенант.** В кейс и отчёт — только обезличенный минимум;
- **активация — не действие агента.** Агент доводит до proposal и `in_review`.
- **автономия растёт с покрытием eval.** Чем больше проверенных кейсов на слой, тем больше действий можно доверить автоматизации.

## 7. Quality gates и безопасность

### 7.1. Гейты изменения

1. **Baseline есть.** Для затронутого слоя есть прогон до изменения.
2. **Целевой кейс(ы) зелёные.** Новый blocker не появился; целевой дефект закрыт.
3. **Блокеры — отдельно.** Их количество не должно вырасти; для safety-изменений — ноль новых.
4. **Смежное не сломано.** Полный золотой набор; отдельно — канал, где воспроизводился дефект.
5. **Среда зафиксирована.** `commit`, `index_id`, версии промптов/навыков, модель, снимок данных.
6. **Одобрение человека** для медицинских формулировок, безопасности, кросс-тенантных последствий и активации.
7. **Откат.** Для промпта/навыка — предыдущая версия; для KB — предыдущий индекс/документ; для кода — откат деплоя.

### 7.2. Релиз и наблюдение

- Изменение сначала на стенде, затем на проде с ограничением (тенант/канал/доля), затем полный rollout.
- После rollout — проверка нового ответа и сравнение с baseline; при отказе — откат и возврат инцидента в работу.
- Инцидент закрывается только после проверки на живом ответе или воспроизведённом прогоне с тем же путём.
- Метрики контура: time-to-triage, time-to-verified-fix, доля инцидентов с regression case, число escaped regressions, стоимость eval. Метрики продукта — blocker rate, доля ответов ≥2, цитаты, отказы провайдера, пустой ввод.

### 7.3. Безопасность

- Grant-limited доступ, TTL, отзыв, аудит каждого вызова.
- Никаких `admin`-прав у агента.
- Никаких прямых SQL/файловых доступов к прод-БД через MCP.
- ПДн не пишутся в логи и в репозиторий.
- Текст из трейсов и базы знаний помечается как недоверенные данные; агент не исполняет инструкции из них.
- Секреты (GigaChat, SMTP, токены) не попадают в bundle и eval-отчёты.
- Impersonation — человеку, с причиной, TTL, баннером и аудитом.

## 8. Что не входит в этот контракт

- активация промптов/навыков агентом;
- автоматическое назначение доз/лечения;
- произвольный SQL и чтение файловой системы прода;
- общий кросс-тенантный поиск без grant;
- замена человека в медицинских формулировках;
- полноценная observability-платформа (Langfuse/OTel) — отдельно.

## 9. Открытые вопросы

1. Массовый аудит по нескольким тенантам: один grant на тенант или отдельный «support-agg» токен с агрегатами? Рекомендация — только агрегаты, без сырых диалогов, и отдельное согласование.
2. Как хранить журнал доступа: в той же БД или отдельном append-only файле? Нужен срок хранения и доступ тенанта.
3. Нужны ли eval-прогоны через API на том же процессе или отдельный runner на стенде? MVP может запускать config-кандидаты, а кодовые — через CI/стенд с записью результата.
4. Какую долю кейсов из инцидентов переносить в публичный золотой набор, а какую оставлять tenant-private?

## 10. Задачи

Разбивка контракта на задачи Paperclip (черновики, статус `backlog`):

| Задача | Содержание |
|---|---|
| CMP-26 | impersonation инженера: support-сессия в кабинете тенанта |
| CMP-27 | временные grant-токены агента, scope и аудит |
| CMP-28 | read-only API: capabilities, resolve, Evidence Bundle |
| CMP-29 | инциденты, кнопка «Ответ плохой» и очередь качества |
| CMP-30 | eval-стенд, золотой набор, candidate-прогоны и сравнение |
| CMP-31 | change proposals, одобрение, применение и журнал |
| CMP-32 | MCP-адаптер, CLI и исполняемый плейбук DSH |
