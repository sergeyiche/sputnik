# VK-бот для «Заботы»: план подключения канала

Дата: 06.12.2026
Статус: базовая реализация (mock); реальный community-токен и Callback API — после получения доступа
Связанные документы: [care-architecture.md](care-architecture.md), [care-consent.md](care-consent.md), [care-user-accounts.md](care-user-accounts.md) (архив по Telegram)

## 0. Статус реализации (06.12.2026)

| Блок | Статус |
|---|---|
| `VkBotAdapter` / `MockVkAdapter`: `messages.send`, callback, Long Poll-методы | ✅ |
| `POST /v1/care/webhooks/vk`: confirmation, secret, `ok`, `event_id` dedupe | ✅ |
| `message_new` → `chat_messages`/`care_messages(channel='vk')` | ✅ |
| RAG-ответ → `messages.send` | ✅ (общий `_answer_thread`) |
| `message_allow`/`message_deny` | ✅ |
| `vk.me?ref` привязка | ✅ (логика; нужен реальный community) |
| VK в контактах/`ContactSlots`/сессиях/профилях/админке | ✅ |
| L2.1 invite/outreach VK | ✅ (mock) |
| Long Poll worker | ❌ пока только методы адаптера; продакшен — Callback API |
| Реальный токен/сообщество | ⏳ ждёт доступ |

## 0. Коротко

VK подключаем как второй мессенджер после MAX. Для v1 — **одно сообщество «Спутник»** и один community-token; тенант определяется по профилю/токену привязки, по умолчанию — `parkinson`.

Ключевые факты VK:

- бот — это **сообщество**, а не пользовательский аккаунт;
- отправка — `messages.send` с `peer_id`/`user_id`, `random_id`, `message`;
- события — **Callback API** (prod) или **Bots Long Poll API** (dev);
- бот может писать пользователю, только если тот **написал первым** или **разрешил сообщения** от сообщества;
- список всех пользователей, разрешивших сообщения, через API получить нельзя — храним у себя;
- `vk.me/{group}?ref=...&ref_source=...` передаёт `ref` в `message_new` — используем для привязки к профилю;
- Callback API отвечает `ok` на события и строкой подтверждения на `confirmation`;
- `messages.send` возвращает ошибки `901` (нет разрешения), `902` (приватность), `1021` (нет диалога) — их нужно различать.

## 1. Что уже есть и что переиспользуем

Уже есть:

- `ChannelAdapter` / `InboundUpdate` в `packages/messaging/base.py`;
- MAX-адаптер, mock, webhook и polling;
- `care_contacts`, `care_threads`, `care_messages`, `care_link_tokens`;
- L2.2: входящий текст → RAG → ответ;
- админские «Сессии»/«Профили» с каналом и статусом доставки;
- `care_settings.channel_priority`.

Добавляем VK как ещё один `channel` без переписывания care-слоя.

## 2. Что известно из документации VK

### 2.1. Отправка

`messages.send`:

```http
POST https://api.vk.ru/method/messages.send
Authorization: Bearer <community_token>
Content-Type: application/json

{
  "peer_id": 123456789,
  "message": "Текст",
  "random_id": 123456789,
  "v": "5.199"
}
```

- `peer_id` для диалога = id пользователя; для беседы — `2000000000 + chat_id`; для сообщества — `-group_id`.
- `random_id` — int32, уникален в диалоге за последний час/100 сообщений; защищает от дублей.
- `message` — до 9000 символов (проверять фактический лимит на актуальной версии).
- community-token: до 20 запросов/с.
- ответ: `{"response": <message_id>}` или `{"error": {...}}`.
- ошибки: `901` — пользователь не разрешил сообщения; `902` — приватность; `1021` — нет диалога; `6/9` — rate limit/flood.

### 2.2. Callback API

Структура:

```json
{
  "type": "message_new",
  "event_id": "…",
  "v": "5.199",
  "object": {"message": {"from_id": 1, "peer_id": 1, "text": "…", "id": 2, "ref": "token"}},
  "group_id": 123
}
```

- `confirmation` — вернуть строку подтверждения из настроек сообщества (или `groups.getCallbackConfirmationCode`).
- `secret` — произвольная строка в поле `secret`; сверять constant-time.
- На каждое событие — HTTP 200 и строка `ok`.
- `event_id` — уникальный; повторные доставки нужно дедуплицировать.
- Ошибки доставки: VK повторяет с `X-Retry-Counter`; можно вернуть `410/429/503` + `Retry-After`.
- Настройка: `groups.addCallbackServer`, `groups.editCallbackServer`, `groups.setCallbackSettings`, `groups.getCallbackConfirmationCode`.

### 2.3. Bots Long Poll API

- `groups.getLongPollServer` → `server`, `key`, `ts`;
- `GET {server}?act=a_check&key=…&ts=…&wait=25`;
- ответ `{"ts": "...", "updates": [...]}`; ошибки `failed: 1/2/3`:
  - 1 — история устарела, взять новый `ts`;
  - 2 — истёк `key`, перезапросить сервер;
  - 3 — потеряна информация, перезапросить `key` и `ts`.
- Для dev; для прода — Callback API.

### 2.4. События

Нужны:

| Событие | Зачем |
|---|---|
| `message_new` | входящее сообщение, ответ, `ref` для привязки |
| `message_allow` | пользователь разрешил сообщения; можно писать |
| `message_deny` | пользователь запретил; блокируем |
| `message_typing_state` | опционально: presence/typing |
| `confirmation` | подтверждение Callback API |

`message_allow` содержит `user_id` и `key`; `message_deny` — `user_id`.
`message_new` для API ≥ 5.103: `object.message` + `object.client_info`.

### 2.5. Привязка и ограничения

- Бот **не может** написать по короткому адресу/username без диалога.
- Пользователь пишет первым или разрешает сообщения — это согласие на ответы.
- `vk.me/{community}?ref=<token>&ref_source=care` или `vk.com/write-<group_id>?ref=...` — `ref` возвращается в `message_new`.
- Список всех разрешивших через API не получить; храним `care_contacts`/`care_threads`.
- Ошибки 901/902 — не ретраить, помечать `privacy_restricted`/`blocked`.

## 3. Архитектура

```
VK Callback API ──► POST /v1/care/webhooks/vk
                         │  confirmation / secret / event_id
                         ▼
                 VkBotAdapter.parse_update
                         │
          ┌──────────────┴──────────────┐
          ▼                             ▼
   message_new                    message_allow/deny
   запись в DialogueStore         consent / block
   ответ RAG → messages.send
```

Новый пакет:

```
packages/messaging/vk/
  adapter.py     VkBotAdapter (messages.send, callbacks, long poll)
  updates.py     нормализация событий (опционально)
  mock.py        MockVkAdapter
packages/care/vk_polling.py
```

## 4. Модель данных

Добавить `vk` в каналы:

- `care_contacts.channel` — `phone|email|max|telegram|vk`;
- `care_threads.channel` — `max|sms|email|vk`;
- `care_messages.channel` — `widget|max|sms|email|vk`;
- `care_settings.channel_priority` — например `["max","vk","sms","email"]`;
- `care_link_tokens.channel` — `max|vk`.

`care_contacts` для VK:

| Поле | Значение |
|---|---|
| `value` | как дал пользователь (`vk.com/anna`, `@anna`, `id123`) |
| `normalized` | username/id без ссылки |
| `external_id` | VK user_id после `message_new` |
| `external_chat_id` | `peer_id` |
| `status` | `unverified → bound → blocked` |

`care_threads`:

- `external_id = user_id`;
- `external_chat_id = peer_id`;
- `dialogue_session_id` — та же сессия виджета/новая `vk-<tenant>-<user_id>`.

## 5. Привязка через `vk.me?ref`

1. Пользователь оставляет VK-контакт в виджете.
2. Care-слой создаёт `care_link_tokens(channel='vk', profile_id, session_id)`.
3. Показывает ссылку:
   `https://vk.me/<community>?ref=<token>&ref_source=care`.
4. Пользователь открывает и пишет боту.
5. `message_new` содержит `message.ref`; сервер ищет токен, проверяет TTL/одноразовость.
6. `care_contacts.status='bound'`, `external_id=from_id`, `peer_id`; создаёт `care_threads`.
7. Бот отвечает приветствием; далее обычный RAG-диалог.

Если `ref` нет (пользователь нашёл сообщество сам):

- тенант по умолчанию `CARE_DEFAULT_TENANT_SLUG` (сейчас `parkinson`);
- создаётся профиль/сессия `vk-<tenant>-<user_id>`;
- можно попросить написать, откуда пришёл, но не блокировать ответ.

## 6. Исходящие сообщения

`VkBotAdapter.send_text(peer_id, text, *, random_id=None)`:

- `random_id` — из `care_messages.id`/UUID, int32; сохранять для retry;
- `peer_id` — из `care_threads.external_chat_id`/`external_id`;
- ответ 200 с `response` → `external_message_id`;
- ошибки:
  - `901` → `status='privacy_restricted'`, не ретраить;
  - `902` → `blocked`;
  - `1021` → `no_dialog`, нужен invite;
  - `6/9` → retry/backoff;
  - `914` → разбить текст (лимит).
- текст резать на части по 4000–9000; не резать посередине слова;
- `dont_parse_links=1` для первого сообщения, чтобы не было сниппетов;
- `random_id` защищает от дублей при повторе.

## 7. Входящие и ответы

1. Callback: проверить `secret`; `confirmation` → строка; остальное → `ok` сразу.
2. `event_id` дедуп (таблица `care_webhook_events` или `care_messages.external_message_id`).
3. `message_new`:
   - `from_id`, `peer_id`, `text`, `ref`, `message.id`;
   - записать `chat_messages(channel='vk')`;
   - `care_messages(direction='inbound', status='received')`;
   - при `ref` — привязка;
   - иначе найти `care_threads` по `user_id`; если нет — default tenant.
4. Ответ:
   - tenant context → `RAGPipeline.query`;
   - `care-card` digest;
   - strip citations;
   - `dialogue.record_assistant_message(channel='vk')`;
   - `messages.send`;
   - `care_messages(status='sent'/'failed')`.
5. `message_allow` — сохранить consent `care_messaging`/`vk`; `message_deny` — revoke + block.
6. `message_typing_state` — опционально обновить `care_presence.last_typing_at`.

Для webhook ответ RAG выполнять **после** `ok` (background task/очередь), чтобы уложиться в таймаут VK.

## 8. L2 и контактные сценарии

- Контакт VK без диалога → invite `vk.me?ref`; нельзя `messages.send` по username.
- Контакт VK с `peer_id` и разрешением → L2.1 сообщение.
- `901/902` → fallback email/оператор, статус `privacy_restricted`.
- `message_allow` — отдельное согласие; хранить `care_consents(scope='care_messaging', channel='vk')`.
- В тексте 10-минутной просьбы добавить VK: «MAX, VK, телефон или email».
- `ContactSlots` расширить `vk`; извлекать `vk.com/...`, `vk.me/...`, «ВКонтакте», `id...`; не путать с Telegram/MAX.

## 9. Мультитенантность

> **Актуально на 11.12.2026:** принята dedicated-модель: у каждого тенанта своё сообщество и свой токен. См. [channel-routing.md](channel-routing.md). Текст ниже — историческая рекомендация v1.

**Историческая рекомендация v1: одно сообщество «Спутник»**:

- community-token один;
- тенант по `ref`-токену; без ref — `CARE_DEFAULT_TENANT_SLUG`;
- в первом сообщении называть организацию;
- для нескольких организаций — отдельные сообщества позже (per-tenant token/group).

## 10. Конфигурация

```dotenv
VK_MODE=mock                 # mock|callback|polling
VK_API_BASE=https://api.vk.ru/method
VK_API_VERSION=5.199
VK_GROUP_ID=
VK_COMMUNITY_TOKEN=
VK_COMMUNITY_NAME=
VK_CALLBACK_SECRET=
VK_CALLBACK_CONFIRMATION=
VK_CALLBACK_URL=https://spootnik.online/v1/care/webhooks/vk
```

Community-token: права `messages` (и `manage`, если настраивать Callback API через API).

## 11. Шаги реализации

| Шаг | Что | Результат |
|---|---|---|
| 0 | Создать сообщество VK, включить сообщения, получить community-token с `messages`, включить Callback API | токен, `group_id`, confirmation |
| 1 | `VkBotAdapter` + `MockVkAdapter`: `call`, `send_text`, `parse_update`, `verify_callback`, `get_long_poll_server` | unit-тесты транспорта |
| 2 | `POST /v1/care/webhooks/vk`: confirmation, secret, `ok`, `event_id` dedupe | Callback подтверждается |
| 3 | Запись `message_new` в `chat_messages`/`care_messages`, `channel='vk'` | входящие видны в «Сессиях» |
| 4 | Ответ RAG → `messages.send`, `care_messages` | бот отвечает на вопрос |
| 5 | `vk.me?ref` → `care_link_tokens`, привязка профиля/треда | контакт становится `bound` |
| 6 | `message_allow`/`message_deny` → consent/block | согласия VK |
| 7 | L2.1: invite/сообщение по VK, ошибки 901/902 | VK в «Профилях» |
| 8 | `VkBotAdapter` polling (`groups.getLongPollServer`) для dev | локальная проверка без callback |
| 9 | Админка: `VK` в бейджах/фильтрах/контактах | оператор видит канал |
| 10 | Прод: Callback API, секрет, тест с реальным VK-аккаунтом | пилот |

## 12. Тесты

- `messages.send` mock: success, `901`, `902`, `914`, `6/9`.
- Callback: `confirmation` → точная строка; неверный `secret` → 403; повтор `event_id` → один ответ.
- `message_new` без `ref` → default tenant; с `ref` → профиль/сессия.
- RAG: входящий текст → assistant `channel='vk'` → `care_messages.status='sent'`.
- `message_allow` → consent; `message_deny` → block.
- `vk.me` link token: TTL, one-time, wrong channel.
- Long Poll: `failed: 1/2/3`.
- Admin: `channels=['widget','vk']`, statuses/filters.
- E2E: VK user пишет боту → получает ответ; в «Сессиях» виден VK.

## 13. Риски и решения

| Риск | Решение |
|---|---|
| Нельзя писать по username без диалога | `vk.me?ref` invite; fallback email/оператор |
| Нет списка разрешивших | хранить `care_contacts`/`care_threads`; `message_allow` |
| 901/902 | не ретраить; `privacy_restricted`/`blocked` |
| Callback таймаут | `ok` сразу, RAG в фоне/очереди |
| Повторные события | `event_id` + `random_id` |
| Rate limit | 20 req/s, backoff на 6/9 |
| Несколько сообществ | v1 одно; per-tenant позже |
| PII в логах | не логировать текст/контакты |
| Согласие | VK — новый канал; утверждённый текст для MAX/SMS нужно проверить/расширить. Код не выдаёт proactive-согласие при простом старте: только `message_allow` или 10-минутная просьба в виджете |

## 14. Открытые вопросы

1. Одно сообщество «Спутник» или отдельное сообщество фонда? Рекомендация: одно на v1.
2. Кто владелец сообщества VK — АНО или фонд? Нужно для токена и модерации.
3. Нужен ли `message_typing_state` для presence или достаточно `message_new`?
4. Нужны ли вложения/клавиатуры в v1? Рекомендация: только текст.
5. Нужен ли Callback API client certificate (VK рекомендует) или достаточно `secret` + HTTPS?
6. Кто тестирует с реального VK-аккаунта и какой community использовать.

## 15. Источники

- [Callback API](https://dev.vk.ru/ru/api/callback/getting-started)
- [Bots Long Poll API](https://dev.vk.ru/ru/api/bots-long-poll/getting-started)
- [messages.send](https://dev.vk.ru/ru/method/messages.send)
- [Сообщения сообществ](https://dev.vk.ru/ru/api/community-messages/getting-started)
- [События сообществ](https://dev.vk.ru/ru/api/community-events/json-schema)
- [Ключ доступа сообщества](https://dev.vk.ru/ru/api/access-token/community-token)
- [messages.allowMessagesFromGroup](https://dev.vk.ru/ru/method/messages.allowMessagesFromGroup)
