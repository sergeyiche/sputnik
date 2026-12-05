> **АРХИВ (ревизия 3, 05.12.2026).** Этот документ больше не является планом. Telegram исключён по юридическим причинам; MAX Open Client API отклонён из-за лицензии, запрещающей серверную обработку. Итоговый план — [`docs/care-architecture.md`](care-architecture.md), ревизия 3: только официальный MAX Bot API. Документ оставлен как история рассмотренных альтернатив и обоснование отказа.

# «Забота»: режим пользовательских аккаунтов (ревизия 2)

Дата: 05.12.2026
Статус: **архив, не использовать как план**
Заменяет: §10 «Мессенджеры MAX и Telegram», §11.1 «L2.1 — первое сообщение» и сценарий обязательной deep-link привязки из `docs/care-architecture.md`.
Не меняет: L1-таймеры, карточку пользователя, планировщик, согласия, модель `care_tasks` — они остаются в силе.

## 0. Решение и два предупреждения

Принято: **ботов не делаем**. Ассистент пишет с обычного пользовательского аккаунта:

- **Telegram** — через [Telethon](https://docs.telethon.dev/) (MTProto, пользовательская сессия).
- **MAX** — через [Open Client API](https://go.max.ru/openclient) (клиентское приложение MAX, App-ID).

Это снимает главное ограничение ботов: пользовательский аккаунт может написать по `@username` или телефону, если позволяют настройки приватности получателя. Но появляются два ограничения, которые важнее технической реализации.

### 0.1. MAX: публичная лицензия Open Client API запрещает наш сценарий

В [лицензии и документации Open Client API](https://legal.max.ru/openclient-docs) прямо сказано:

> «Open Client API предназначен для создания клиентских приложений, которые взаимодействуют с MAX напрямую с устройства пользователя».

> «Приложение не должно использовать собственную серверную часть разработчика или серверную инфраструктуру третьих лиц».

> «Запрещается направлять взаимодействие с Open Client API через: серверы разработчика; прокси-серверы; шлюзы; промежуточные программные интерфейсы; сервисы хранения или обработки данных; иные back-end-компоненты разработчика или третьих лиц».

> «Данные, полученные через Open Client API, не должны передаваться на инфраструктуру разработчика или третьих лиц…»

> «Запрещается… создание баз данных, архивов, профилей пользователей…»

«Забота» — это серверный сценарий: карточка, планировщик, база, RAG и исходящие сообщения живут на нашем сервере. В текущей редакции лицензии **это несовместимо с Open Client API**. Это не вопрос кода; это условие участия в программе.

Возможные пути:

1. **Письменное согласование с MAX** на серверную обработку и исходящие сообщения (партнёрское соглашение, отдельный App-ID/условия). Тогда адаптер можно проектировать по их технической документации.
2. **Оставить MAX на Bot API** ([dev.max.ru/docs-api](https://dev.max.ru/docs-api)): это бот, но он легален; минус — пользователь должен сам нажать «Старт», инициатива ограничена.
3. **On-device мост**: приложение MAX Open Client на устройстве, которое локально общается с ассистентом. Тогда карточка и планировщик не могут быть серверными в нынешнем виде; это другая архитектура продукта.
4. **Отложить MAX**, сделать Telegram и виджет, вернуться к MAX после ответа юристов/MAX.

Пока ответа нет, в плане MAX-канал считается **заблокированным на уровне лицензии**, а не «сложным в реализации». Нельзя строить серверный worker на API, который это запрещает.

### 0.2. Telegram: Telethon технически работает, но это userbot-риск

Telethon — полноценный MTProto-клиент пользовательского аккаунта. Он умеет:

- `get_entity('@username')` — найти пользователя;
- `send_message(entity, text)` — написать первым;
- принимать входящие через `events.NewMessage`;
- работать с сессией через `StringSession`.

Но:

- **Telegram ToS запрещает спам** ([telegram.org/tos](https://telegram.org/tos)). Массовые первые сообщения незнакомым людям — это спам с точки зрения платформы, даже если у нас благая цель.
- Новые/непрогретые аккаунты быстро получают `FloodWait`, `PeerFlood`, ограничение отправки или бан. Один аккаунт фонда — это единственная точка отказа; потеря аккаунта = потеря канала.
- Пользователь может запретить сообщения от незнакомых (`USER_PRIVACY_RESTRICTED`); сообщение может попасть в «Запросы», а не в чат.
- Telethon — неофициальный клиент; Telegram может менять API, а автоматизация пользовательского аккаунта всегда находится в серой зоне.

Вывод: Telegram-канал **технически возможен для пилота**, но только при явном согласии получателей, жёстких лимитах, прогретом официальном аккаунте и готовности к блокировке. Для массового «холодного» обзвона это не работает.

---

## 1. Что меняется в архитектуре

### 1.1. Было (боты)

```
бот → deep link → пользователь нажал Start → chat_id → сообщение
```

### 1.2. Стало (пользовательские аккаунты)

```
контакт (@username / телефон) → resolve → user_id/chat_id → сообщение с аккаунта
                                      │
                                      ├─ privacy restricted → email / оператор
                                      ├─ username not found → invalid
                                      └─ flood/ban → пауза аккаунта
```

Deep-link привязка больше **не обязательна**. Но она остаётся полезной как способ дать пользователю ссылку на чат/сайт и как подтверждение личности; токены `care_link_tokens` можно оставить для веб-связки, а не для «разрешения писать».

### 1.3. Новый слой

```
packages/messaging/
  base.py                 ChannelAdapter (send_text, parse_update, health)
  accounts/
    models.py             Account, AccountStatus, AccountLimits
    pool.py               выбор аккаунта, лимиты, lease, health
    crypto.py             шифрование сессий (Fernet/KMS)
    registry.py           адаптеры по channel
  telegram/
    telethon_adapter.py   Telethon: login, resolve, send, events
    telethon_worker.py    отдельный процесс/цикл событий
  max/
    openclient_adapter.py  обёртка SDK (после согласования)
    openclient_bridge.py   sidecar, если SDK не Python
```

`packages/care` не знает, бот это или аккаунт. Он просит `ChannelAdapter.send_text(contact, text)`; адаптер решает, как доставить. Это позволяет позже вернуть Bot API для MAX без переписывания care-слоя.

### 1.4. Ключевые изменения в модели

- `care_accounts` — аккаунты, с которых пишем (по одному на тенанта/канал минимум).
- `care_account_events` — здоровье, лимиты, ошибки, баны.
- `care_contacts.status` — `unverified | resolved | messaged | privacy_restricted | invalid | blocked`.
- `care_tasks.account_id` — задача привязана к конкретному аккаунту с доступной квотой.
- `care_threads.external_id` — `user_id`/`chat_id`, полученный резолвом, а не deep link.
- `care_link_tokens` — опционально, для ссылки на веб-чат/подтверждение, не для права отправки.

---

## 2. Telegram через Telethon

### 2.1. Авторизация и сессия

Нужны:

- `api_id` и `api_hash` приложения Telegram (my.telegram.org), **не** токен бота;
- номер телефона аккаунта;
- пароль 2FA, если включён;
- сессия (`StringSession` или SQLite), которую нельзя терять.

Первичный вход — интерактивный, вне продакшена:

```bash
python -m scripts.telegram_login --account fund-main
# вводит телефон, код, 2FA; сохраняет зашифрованную сессию
```

Правила:

- Сессия хранится в `care_accounts.session_enc` (Fernet, ключ в секретах/KMS), а не в git и не в логах.
- `api_id`/`api_hash` — в секретах; один раз на приложение.
- Включить 2FA на аккаунте; хранить пароль в секретах.
- Не запускать один аккаунт из нескольких процессов одновременно: Telethon-клиент — singleton на аккаунт.
- При компрометации — `log_out`/revoke сессии, перевыпуск.

### 2.2. Разрешение контакта

| Контакт | Как резолвим | Ограничения |
|---|---|---|
| `@username` | `client.get_entity('@username')` | username может не существовать/смениться; приватность может запретить сообщение |
| Телефон | `contacts.ResolvePhone` (если поддерживается слоем) или `ImportContacts` | `ImportContacts` добавляет номер в контакты аккаунта — нежелательно; приватность «кто может найти меня по номеру» |
| `user_id` уже известен | `client.get_entity(user_id)` | самый надёжный вариант |
| Ссылка `t.me/...` | `get_entity` | только публичные |

После резолва сохраняем `external_id`, `access_hash` (если нужен для повторных запросов), `username`, `status='resolved'`. `access_hash` — чувствительное значение, не логировать.

Если резолв не удался:

- `UsernameNotOccupiedError` / `ValueError` → `status='invalid'`, письмо/оператор;
- `UserPrivacyRestrictedError` → `status='privacy_restricted'`, fallback email/оператор;
- `FloodWaitError` → пауза аккаунта, задача откладывается;
- `PeerFloodError` → стоп отправки, ручная проверка аккаунта.

### 2.3. Отправка

```python
async with account.client() as client:
    entity = await client.get_entity(contact.username_or_phone)
    msg = await client.send_message(
        entity,
        text,
        parse_mode=None,        # без markdown: меньше ошибок и подозрений
        link_preview=False,     # ссылку в первом сообщении не даём
    )
```

Правила первого сообщения:

- без ссылок, без вложений, без массовой одинаковой рассылки;
- персонализация из карточки (имя, тема);
- 1–3 предложения, один вопрос;
- идентификация: «ИИ-ассистент „Спутник“ фонда …»;
- opt-out: «если не хотите — напишите „стоп“»;
- не отправлять, если пользователь не дал явного согласия на сообщение в Telegram.

### 2.4. Входящие

Telethon-клиент живёт в отдельном процессе `messaging-worker`:

```python
@client.on(events.NewMessage(incoming=True))
async def on_message(event):
    if event.is_private:
        await inbound_queue.put(normalize(event))
```

- `events.NewMessage` + `events.MessageEdited` (по желанию).
- После реконнекта — `await client.catch_up()` и дедупликация по `(account_id, chat_id, message_id)`.
- Ответы генерирует care-слой; Telethon-процесс только принимает/отправляет.
- Не запускать Telethon в HTTP-процессе FastAPI: один event loop, один клиент, отдельный контейнер.

### 2.5. Лимиты и прогрев

Telegram не публикует точные лимиты; они динамические. Консервативные defaults:

| Параметр | Новый аккаунт | Прогретый аккаунт |
|---|---|---|
| Первых сообщений в день | 5–10 | 20–30 |
| Интервал между сообщениями | 60–120 с | 20–60 с |
| Одинаковый текст многим | запрещено | запрещено |
| Сообщений одному пользователю в сутки | 1 | 1–2 |
| Ссылки в первом сообщении | нет | нет |
| Массовая рассылка | нет | нет |

- Случайный jitter ±30%.
- Не отправлять в ночное время (quiet hours).
- При `FloodWaitError` — ждать указанное время, не обходить.
- При `PeerFloodError` — остановить аккаунт, не пытаться «дожать».
- Следить за `account.getAuthorizations`, `help.getNearestDc`, `GetMe`; периодический health-check.
- Прогрев: возраст аккаунта, аватар, био, 2FA, несколько обычных диалогов. Не создавать «пачку» новых аккаунтов под рассылку.

### 2.6. Приватность получателя

Даже с `@username` сообщение может не дойти:

- пользователь запретил сообщения от незнакомых;
- сообщение попадает в «Запросы» и может быть не замечено;
- пользователь заблокировал аккаунт.

Fallback-матрица:

| Ситуация | Действие |
|---|---|
| `USER_PRIVACY_RESTRICTED` | email/оператор; в виджете — «напишите нам в Telegram сами» |
| `USER_IS_BLOCKED` | `status='blocked'`, больше не писать |
| `PEER_FLOOD` | пауза аккаунта, ручная проверка |
| `FLOOD_WAIT` | отложить задачу на указанный срок |
| username не найден | `status='invalid'`, email/оператор |

### 2.7. Аккаунт — не «расходник»

Для фонда нужен **официальный, прогретый аккаунт** с именем и аватаром фонда/ассистента. Если аккаунт забанят, пострадает не только «Забота», но и живая связь с людьми. Поэтому:

- один аккаунт — один тенант (или один фонд);
- не использовать личный аккаунт сотрудника;
- не покупать аккаунты;
- не делать массовые рассылки;
- иметь резервный аккаунт и процедуру восстановления;
- логировать только метаданные, не тексты.

---

## 3. MAX через Open Client API

### 3.1. Что известно

- Open Client API — для альтернативных клиентских приложений MAX, работающих **на устройстве пользователя**.
- Нужен App-ID, сертификат участника программы, техническая документация; доступ выдаётся после заявки и проверки.
- Публичная документация не содержит методов; полная — только участникам.
- Лицензия запрещает серверную часть, прокси, шлюзы, хранение и передачу данных разработчику, профили пользователей и автоматические действия без явного согласия.

### 3.2. Что это значит для «Заботы»

Серверный сценарий (карточка + планировщик + отправка) **нельзя** реализовать на Open Client API в текущей редакции. Даже если технически получится запустить SDK на сервере, это нарушение лицензии и риск отзыва App-ID/юридических претензий.

Поэтому:

- **не проектируем** MAX-адаптер как обычный серверный клиент;
- **не обещаем** MAX L2 в текущем объёме;
- в коде оставляем `ChannelAdapter` и заглушку `MaxOpenClientAdapter`, которая включается только после письменного согласования;
- параллельно рассматриваем Bot API как легальный fallback (но это бот, и он не пишет первым без «Старта»).

### 3.3. Если MAX согласует серверный сценарий

Что нужно получить от MAX:

- письменное подтверждение, что серверная обработка и исходящие сообщения разрешены для нашего App-ID;
- техническую документацию: транспорт (WebSocket/HTTP), авторизация, события, отправка, лимиты;
- SDK и язык (если SDK не Python — sidecar на Node/Go/Kotlin);
- требования к хранению сессий и данных;
- условия модерации и ответственности.

Только после этого:

- `MaxOpenClientAdapter` с `send_text`, `resolve_contact`, `events`;
- отдельный процесс `max-client-worker` (sidecar), который держит соединение;
- сессия/устройство/App-ID в `care_accounts`;
- те же лимиты и consent-политики, что для Telegram.

### 3.4. Если MAX не согласует

Варианты:

1. **Bot API** для MAX: пользователь сам запускает бота; L2 = приглашение, не «холодное» сообщение. Это возвращает нас к deep-link сценарию из `docs/care-architecture.md`, но только для MAX.
2. **Отложить MAX** и запустить Telegram + виджет.
3. **Искать партнёрский канал** (например, официальный бизнес-аккаунт MAX, если появится API).

Рекомендация: **не блокировать Telegram и L1 из-за MAX**. Сделать транспорт абстрактным, MAX оставить выключенным до юридического ответа.

---

## 4. Идентичность и контакты без обязательной привязки

### 4.1. Откуда берём `external_id`

| Канал | Контакт | Действие | Если не вышло |
|---|---|---|---|
| Telegram | `@username` | `get_entity` → send | email/оператор |
| Telegram | телефон | `ResolvePhone`/`ImportContacts` → send | email/оператор |
| Telegram | `user_id` | send | — |
| MAX | username/phone | Open Client search (после согласования) | email/оператор |
| Email | email | письмо | — |
| Phone | телефон | оператор (SMS-провайдера нет) | — |

### 4.2. Статусы контакта

```
unverified → resolved → messaged
     │           │
     │           ├─ privacy_restricted
     │           ├─ invalid
     │           └─ blocked
     └─ invalid
```

- `unverified` — контакт получен, но не резолвили.
- `resolved` — есть `external_id`, можно писать.
- `messaged` — первое сообщение отправлено.
- `privacy_restricted` — получатель запретил сообщения; fallback.
- `invalid` — username/phone не найден.
- `blocked` — получатель заблокировал аккаунт.

### 4.3. Что делать с deep link

Deep link больше не нужен для права отправки. Но он остаётся полезным:

- ссылка «открыть чат с ассистентом» в письме/виджете;
- подтверждение, что человек хочет продолжить именно с этого аккаунта;
- переход в веб-чат, если мессенджер недоступен.

`care_link_tokens` можно оставить, но не делать обязательным шагом L2.

---

## 5. Планировщик и пул аккаунтов

### 5.1. Новые таблицы

```sql
CREATE TABLE care_accounts (
    id              INTEGER PRIMARY KEY,
    tenant_id       INTEGER NOT NULL REFERENCES tenants(id),
    channel         TEXT NOT NULL,              -- telegram|max
    label           TEXT NOT NULL,              -- fund-main
    phone           TEXT NOT NULL DEFAULT '',
    username        TEXT NOT NULL DEFAULT '',
    external_id     TEXT NOT NULL DEFAULT '',   -- user_id аккаунта
    session_enc     TEXT NOT NULL DEFAULT '',   -- зашифрованная сессия
    status          TEXT NOT NULL DEFAULT 'warming',
                                                -- warming|active|limited|banned|disabled
    daily_limit     INTEGER NOT NULL DEFAULT 10,
    sent_today      INTEGER NOT NULL DEFAULT 0,
    sent_date       TEXT NOT NULL DEFAULT '',
    min_interval_s  INTEGER NOT NULL DEFAULT 60,
    last_sent_at    TEXT,
    last_error      TEXT NOT NULL DEFAULT '',
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    UNIQUE (tenant_id, channel, label)
);

CREATE TABLE care_account_events (
    id          INTEGER PRIMARY KEY,
    account_id  INTEGER NOT NULL REFERENCES care_accounts(id) ON DELETE CASCADE,
    tenant_id   INTEGER NOT NULL,
    kind        TEXT NOT NULL,   -- login|health|flood|peer_flood|privacy|ban|logout
    payload_json TEXT NOT NULL DEFAULT '{}',
    created_at  TEXT NOT NULL
);

ALTER TABLE care_tasks ADD COLUMN account_id INTEGER;
ALTER TABLE care_contacts ADD COLUMN access_hash TEXT NOT NULL DEFAULT '';
```

### 5.2. Выбор аккаунта

Исполнитель задачи:

1. Берёт `care_tasks` с `kind='l2_outreach'` и `account_id IS NULL`.
2. Выбирает активный аккаунт тенанта/канала с `sent_today < daily_limit`, `last_sent_at + min_interval < now`, `status='active'`.
3. Атомарно резервирует слот: `sent_today += 1`, `last_sent_at = now`, `care_tasks.account_id = ...`.
4. Выполняет резолв и отправку.
5. При ошибке возвращает слот (если сообщение не ушло) и ставит аккаунт на паузу при `flood/peer_flood/ban`.

### 5.3. Лимиты

- На аккаунт: дневной лимит, минимальный интервал, jitter.
- На профиль: не более 1 первого сообщения в 24 часа, 3 в неделю.
- На тенант: общий дневной лимит.
- На текст: не отправлять одинаковый текст более чем N раз; персонализация обязательна.
- При `FloodWait` — учитывать указанное время, не обходить.
- При `PeerFlood` — стоп аккаунта, алерт.

### 5.4. Где живёт Telethon

- Отдельный контейнер `messaging-worker` (или процесс) с одним event loop на аккаунт.
- HTTP API не держит Telethon-клиент.
- Care worker ставит задачи; messaging-worker отправляет и принимает.
- Общая очередь — `care_tasks` + `care_messages`; межпроцессное взаимодействие через SQLite.

Это важное изменение: **нельзя** запускать Telethon внутри FastAPI lifespan, если аккаунтов больше одного и нужны реконнекты. Отдельный процесс проще перезапускать и мониторить.

---

## 6. Согласие, антиспам и юридические риски

### 6.1. Согласие

- Отправка в мессенджер — только при явном `care_messaging` согласии.
- В виджете: текст «Оставляя контакт, вы соглашаетесь, что ассистент может написать вам в выбранном мессенджере. Отписаться — „стоп“».
- В мессенджере: первое сообщение содержит напоминание и opt-out.
- «Стоп» → `care_consents` revoked, `care_contacts.status='blocked'`, задачи отменены.
- Не писать повторно после игнорирования двух сообщений.

### 6.2. Антиспам-правила

- Никаких «холодных» списков и покупных баз.
- Только пользователи, которые сами оставили контакт и согласие.
- Персонализация из карточки; одинаковые тексты — запрещены.
- Без ссылок и вложений в первом сообщении.
- 1 сообщение в 24 часа одному человеку; максимум 3 в неделю.
- Ночью не писать.
- При жалобе/блокировке — стоп, разбор.
- Мониторить `FloodWait`, `PeerFlood`, `USER_PRIVACY_RESTRICTED`, `USER_IS_BLOCKED`.

### 6.3. Юридические риски

- Telegram — иностранный сервис; передача ПДн (особенно о здоровье) может быть трансграничной. Нужна оценка юриста и отдельное согласие.
- Telegram ToS запрещает спам; аккаунт могут ограничить/забанить.
- MAX Open Client API в текущей лицензии запрещает серверную обработку; использование без согласования — нарушение.
- 152-ФЗ: согласие, цель, минимизация, хранение, удаление; карточка о здоровье — специальная категория.
- Хранение сессий — критично: компрометация = доступ к аккаунту. Шифрование, ротация, аудит.

---

## 7. Что остаётся без изменений

- L1-таймеры 3/10 минут.
- `care_profiles`, `care_contacts`, `care_consents`, `care_profile_facts`, `care_profile_revisions`.
- `care_tasks`, planner/executor, presence, poll.
- `care-card`, `care-followup`, `care-messenger` как навыки.
- Consent/retention/админка.
- `contact-request` и письмо в фонд.

Меняется только **транспорт L2** и **привязка контакта**: вместо «бот + deep link» — «аккаунт + resolve + send».

---

## 8. Этапы (обновлённые)

| Этап | Что | Зависимость |
|---|---|---|
| 0 | CareStore, planner/worker, presence, poll, shadow mode | нет |
| 1 | L1a: nudge, карточка | этап 0 |
| 2 | L1b: contact ask, consent | этап 0 |
| 3 | Telethon: аккаунт, логин, resolve, send, лимиты | api_id/api_hash, официальный аккаунт, юрист |
| 4 | Telegram L2.1 + inbound | этап 3 |
| 5 | MAX: решение по лицензии | ответ MAX/юриста |
| 6 | MAX-адаптер (если согласовано) или Bot API fallback | этап 5 |

Рекомендация: **этапы 0–4** не блокировать MAX. MAX-канал включать только после письменного ответа.

---

## 9. Что нужно от вас

1. **MAX**: есть ли уже одобренный App-ID и письменное разрешение на серверную обработку/исходящие сообщения? Если нет — согласны ли оставить MAX на Bot API или отложить?
2. **Telegram**: какой аккаунт используем? Официальный аккаунт фонда (прогретый, с 2FA) или новый? Есть ли `api_id`/`api_hash` и номер?
3. **Согласие**: подтверждаем явный opt-in на сообщения в мессенджере? Без него Telethon-рассылка — это спам и риск бана.
4. **Лимиты**: какой дневной объём первых сообщений считаем безопасным на старте (например, 10–20 в день на аккаунт)?
5. **Fallback**: если Telegram-приватность не пускает, пишем email/звонок оператора — ок?
6. **Юрист**: готов ли фонд оценить Telegram/152-ФЗ и текст согласия до пилота?

---

## Приложение A. Telethon: минимальный адаптер

```python
from telethon import TelegramClient, events
from telethon.sessions import StringSession
from telethon.errors import (
    FloodWaitError,
    PeerFloodError,
    UserPrivacyRestrictedError,
    UserIsBlockedError,
    UsernameNotOccupiedError,
)


class TelethonAdapter:
    channel = "telegram"

    def __init__(self, account: Account, session: StringSession):
        self.account = account
        self.client = TelegramClient(
            session,
            api_id=settings.telegram_api_id,
            api_hash=settings.telegram_api_hash,
            device_model="Sputnik Care",
            system_version="1.0",
            app_version="1.0",
        )

    async def resolve(self, contact: Contact) -> str:
        entity = await self.client.get_entity(contact.username or contact.phone)
        return str(entity.id)

    async def send_text(self, contact: Contact, text: str) -> SendResult:
        try:
            entity = await self.client.get_entity(contact.username or contact.phone)
            msg = await self.client.send_message(
                entity, text, parse_mode=None, link_preview=False
            )
            return SendResult.ok(external_id=str(msg.id))
        except FloodWaitError as exc:
            return SendResult.retry_after(exc.seconds, "flood_wait")
        except PeerFloodError:
            return SendResult.account_pause("peer_flood")
        except UserPrivacyRestrictedError:
            return SendResult.fallback("privacy_restricted")
        except UserIsBlockedError:
            return SendResult.blocked("user_blocked")
        except (UsernameNotOccupiedError, ValueError):
            return SendResult.invalid("not_found")

    async def listen(self, on_message):
        @self.client.on(events.NewMessage(incoming=True))
        async def handler(event):
            if event.is_private:
                await on_message(self.normalize(event))
        await self.client.run_until_disconnected()
```

## Приложение B. Переменные окружения

```dotenv
# Telegram (Telethon)
TELEGRAM_API_ID=
TELEGRAM_API_HASH=
TELEGRAM_ACCOUNT_LABEL=fund-main
TELEGRAM_SESSION_KEY=          # ключ шифрования сессий (Fernet)
TELEGRAM_DAILY_LIMIT=10
TELEGRAM_MIN_INTERVAL_SECONDS=60

# MAX (только после согласования)
MAX_OPENCLIENT_APP_ID=
MAX_OPENCLIENT_SDK=            # python|node|go|kotlin
MAX_OPENCLIENT_BRIDGE_URL=     # если sidecar

# Care
CARE_ENABLED=false
CARE_WORKER_ENABLED=false
CARE_SHADOW_MODE=true
```

## Приложение C. Источники

- Telethon: [Client Reference](https://docs.telethon.dev/en/stable/quick-references/client-reference.html), [Sessions](https://docs.telethon.dev/en/stable/concepts/sessions.html), [Errors](https://docs.telethon.dev/en/stable/concepts/errors.html).
- Telegram ToS (спам): [telegram.org/tos](https://telegram.org/tos).
- Telegram API Terms: [core.telegram.org/api/terms](https://core.telegram.org/api/terms).
- MAX Open Client: [go.max.ru/openclient](https://go.max.ru/openclient), [лицензия и документация](https://legal.max.ru/openclient-docs).
- MAX Bot API (fallback): [dev.max.ru/docs-api](https://dev.max.ru/docs-api).
