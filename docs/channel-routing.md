# Каналы и маршрутизация: dedicated-модель

Дата: 11.12.2026
Статус: решение принято; этапы 1–3 реализованы, каналы ещё не включены в прод
Связанные документы: [multitenancy.md](multitenancy.md), [care-architecture.md](care-architecture.md), [vk-bot-plan.md](vk-bot-plan.md), [vk-community-setup.md](vk-community-setup.md)

## 0. План работ

| Этап | Что | Статус |
|---|---|---|
| 1 | Реестр `channel_accounts` / `tenant_channels`, `account_id` в `care_*` | ✅ |
| 2 | Per-account вебхуки MAX/VK, секреты, `group_id`, резолвер `account → tenant`, fail-closed | ✅ |
| 3 | Удаление `CARE_DEFAULT_TENANT_SLUG` и `thread_by_external_any` из маршрутизации | ✅ |
| 4 | Seed/backfill текущих parkinson MAX/VK-аккаунтов | ✅ `scripts/seed_channels.py` |
| 5 | Регистрация help-бота и `privet@`, включение help | 🟡 MAX-токен получен, аккаунт `max-help` заведён в mock; live и почта — после деплоя |
| 6 | Разделение VK: `fondparkinson` → parkinson, платформенное сообщество → help | 🟡 `vk-help` заведён (sputnik_orbita, id 244044170), права и confirmation получены; callback на `/vk-help/vk` — после деплоя |
| 7 | Входящая почта (IMAP-воркер, `Reply-To`, `Message-ID`, Sent-копия) | 🟡 транспорт и воркер готовы, аккаунт `mail-help` в mock; ждём доступы Яндекс Почты |
| 8 | Консоль оператора: аккаунты, статус модерации, тест, ротация | ⏳ не начато |
| 9 | Per-account outreach (адаптеры и ссылки в CareService) | ✅ базово |
| 10 | Тесты изоляции аккаунтов и миграции | ✅ `tests/unit/test_channel_routing.py` |
| 11 | Навык help «Подключение Спутника» (contact-request) для всех каналов | ✅ `scripts/seed_help_skill.py` |

Реализованные контракты:

- `POST /v1/care/webhooks/{account_key}/max`
- `POST /v1/care/webhooks/{account_key}/vk`
- старые `POST /v1/care/webhooks/max|vk` работают только при **одном** активном аккаунте провайдера и иначе возвращают `404` — это защита от случайного включения второго бота;
- `python scripts/seed_channels.py --tenant <slug> --backfill` — создаёт аккаунты и переносит `account_id` на старые треды/сообщения.

Ограничения текущего этапа:

- в `care_threads` остаётся старый уникальный ключ `(tenant_id, channel, external_id)`; один тенант — один аккаунт на канал. Если понадобятся два аккаунта одного провайдера у тенанта (переходный период), потребуется пересборка таблицы;
- `tenant_channels` — 1:1 с аккаунтом;
- почта и консоль оператора ещё не реализованы;
- SQLite в контейнере требует `PRAGMA temp_store=MEMORY` для массовых `UPDATE` (иначе возможна ошибка `unable to open database file`); это уже включено в `CareStore`.

## 1. Решение

Отказываемся от shared-ботов: **у каждого тенанта свой бот MAX, своё сообщество VK и свой почтовый ящик**. Общих ботов между тенантами нет.

Что это даёт:

- маршрутизация становится детерминированной: аккаунт канала принадлежит ровно одному тенанту, поэтому входящее не нужно угадывать по пользователю;
- бренд тенанта совпадает с брендом бота;
- тенант может быть оператором своих данных, платформа — обработчиком;
- блокировка, rate limit, утечка токена и сбой одного бота не затрагивают остальных.

Чем платим:

- онбординг: создание бота/сообщества/ящика, верификация MAX, модерация, передача токена, вебхук, тест;
- N аккаунтов в эксплуатации: секреты, ротация, мониторинг, поддержка;
- жёсткий лимит MAX: 5 ботов на профиль организации/ИП и 2 на профиль самозанятого;
- миграция пользователей при смене бота: история диалога и `external_id` не переносятся.

MAX и VK для тенантов — **Premium**. Виджет остаётся базовым; по почте решение открыто (см. §13).

## 2. Термины

| Термин | Значение |
|---|---|
| `channel_account` | Транспорт: конкретный MAX-бот, VK-сообщество или почтовый ящик |
| `tenant_channel` | Включение канала у тенанта, адрес и презентация |
| `owner` | `platform` или `tenant` — кто владелец профиля/сообщества/домена |
| `mode` | `mock` или `live` — режим транспорта |
| `status` | `draft`, `moderation`, `active`, `disabled`, `error` |

`owner` — не то же самое, что `tenant_id`. Бот может быть заведён на профиле платформы, но принадлежать тенанту логически. Это временное состояние: при первой возможности аккаунт переводится на профиль тенанта.

## 3. Модель данных

```sql
channel_accounts (
    id              INTEGER PRIMARY KEY,
    key             TEXT NOT NULL UNIQUE,      -- 'max-help', 'vk-parkinson', 'mail-help'
    provider        TEXT NOT NULL,             -- max | vk | email
    tenant_id       INTEGER NOT NULL REFERENCES tenants(id),
    owner           TEXT NOT NULL,             -- platform | tenant
    status          TEXT NOT NULL,             -- draft|moderation|active|disabled|error
    mode            TEXT NOT NULL,             -- mock | live
    display_name    TEXT NOT NULL DEFAULT '',
    credentials_ref TEXT NOT NULL DEFAULT '',  -- ссылка на секрет, не сам секрет
    config_json     TEXT NOT NULL DEFAULT '{}',-- api_base, bot_username, group_id, mailbox, imap
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);

tenant_channels (
    id                INTEGER PRIMARY KEY,
    tenant_id         INTEGER NOT NULL REFERENCES tenants(id),
    account_id        INTEGER NOT NULL UNIQUE REFERENCES channel_accounts(id),
    channel           TEXT NOT NULL,           -- max | vk | email
    address           TEXT NOT NULL DEFAULT '',-- публичный адрес/ссылка
    enabled           INTEGER NOT NULL DEFAULT 0,
    presentation_json TEXT NOT NULL DEFAULT '{}', -- intro, welcome, reply_to, sender_name
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL
);
```

Изменения в существующих таблицах:

- `care_link_tokens.account_id` — токен приглашения знает, в какой именно бот ведёт;
- `care_threads.account_id`; индекс `(account_id, channel, external_id)`; старый уникальный `(tenant_id, channel, external_id)` пока сохраняется — см. ограничения в §0;
- `care_messages.account_id`; уникальность `(account_id, channel, external_message_id)`;
- `care_webhook_events.account_id`; первичный ключ `(account_id, channel, event_id)`.

`care_settings` остаётся per-tenant: там тексты, quiet hours, shadow mode, channel priority. Секретов там нет.

`channel_identities` для маршрутизации **не нужна**: аккаунт уже принадлежит тенанту. Она может понадобиться позже только для склейки профилей между каналами, и то по согласию.

## 4. Маршрутизация

| Канал | Ключ | Правило |
|---|---|---|
| Виджет | `Host` | Без изменений: `{slug}.{домен}` → тенант |
| MAX | `account_key` из URL вебхука | Аккаунт → тенант; пользователь внутри бота уже принадлежит этому тенанту |
| VK | `account_key` + `group_id` | Аккаунт → тенант; `group_id` обязан совпасть с настройкой аккаунта |
| Email | Ящик/аккаунт | `Delivered-To`/ящик → аккаунт → тенант; без алиасов между тенантами |

Общие правила:

- **Никакого default-тенанта.** Нет аккаунта, аккаунт выключен или не найден — `404`, без вызова RAG и без записи в чужой тред.
- **Никакого `thread_by_external_any`.** Сначала резолвим аккаунт и тенанта, потом ищем тред строго по `(account_id, channel, external_id)`.
- **Секрет проверяется до парсинга.** У каждого аккаунта свой `webhook_secret`; сравнение constant-time.
- **Вебхук-URL per-account:** `/v1/care/webhooks/{account_key}/max` и `/v1/care/webhooks/{account_key}/vk`. Старые роуты `/webhooks/max|vk` работают только при одном активном аккаунте провайдера и иначе возвращают `404`.
- **`CARE_DEFAULT_TENANT_SLUG` удаляется.** Прямой поиск бота без ссылки — это не «default-тенант», а штатный вход в бота этого тенанта; у него один тенант по определению.

### Личные приглашения и публичные ссылки

Публичная ссылка на бота теперь не требует payload: `max.ru/<bot>` и `vk.me/<community>` уже однозначно указывают на тенанта.

`care_link_tokens` остаются только для личного сценария «виджет → мессенджер»: пользователь оставил контакт, получил одноразовую ссылку с токеном, бот привязал его профиль и сессию. Токен привязан к `account_id`, поэтому даже при нескольких ботах одного тенанта ведёт в нужный.

## 5. MAX

- Бот создаётся на профиле владельца: платформы или тенанта.
- Токен появляется только после модерации; до этого аккаунт в `mode=mock`.
- Никнейм генерируется автоматически по шаблону от ИНН, выбрать красивый нельзя.
- В карточке бота отображается организация-владелец профиля и её бейдж. Поэтому «tenant-owned» — это не только токен, но и профиль тенанта.
- Каждый бот проходит модерацию до 48 часов; настройки на это время заморожены.
- Вебхук настраивается per-account: `set_webhook(url, secret)`; секрет хранится в аккаунте.

### Вебхук MAX

Вебхук — это канал, по которому MAX доставляет входящие события (сообщения, `bot_started`, остановку диалога) в наш API. Исходящие ответы идут по токену бота и в вебхуке не нуждаются. В production MAX требует именно вебхук; Long Polling допускается только для разработки.

В интерфейсе «MAX для бизнеса» настроек вебхука нет. Подписка создаётся через Bot API:

```bash
curl -X POST "https://platform-api2.max.ru/subscriptions" \
  -H "Authorization: <токен бота>" \
  -H "Content-Type: application/json" \
  -d '{
    "url": "https://spootnik.online/v1/care/webhooks/max-help/max",
    "update_types": ["message_created", "bot_started", "bot_stopped", "dialog_removed", "dialog_muted"],
    "secret": "<HELP_MAX_WEBHOOK_SECRET>"
  }'
```

Правила MAX:

- endpoint — только HTTPS на порту 443, сертификат доверенного УЦ (самоподписанные не подходят);
- один endpoint нельзя подключить к нескольким ботам: у help и parkinson URL разные;
- MAX проверяет заголовок `X-Max-Bot-Api-Secret`, если при создании подписки указан `secret`;
- endpoint должен отвечать `200` за 30 секунд; иначе MAX повторяет доставку и через 8 часов отписывается.

URL по аккаунтам:

- help: `https://spootnik.online/v1/care/webhooks/max-help/max`
- parkinson: `https://spootnik.online/v1/care/webhooks/max-parkinson/max`

Утилита: `scripts/max_setup.py` (читает токен и секрет из `env:HELP_MAX`, URL по умолчанию — help):

```bash
.venv/bin/python scripts/max_setup.py info --account max-help
.venv/bin/python scripts/max_setup.py subscriptions --account max-help
.venv/bin/python scripts/max_setup.py set --account max-help --dry-run
.venv/bin/python scripts/max_setup.py set --account max-help
```

**Не запускайте `set` до выкладки прод-роута**: MAX начнёт слать события на ещё не готовый endpoint и через 8 часов отпишется.

Для parkinson вебхук сейчас не настроен, потому что его MAX-аккаунт в `mode=mock`; живой канал фонда — только VK. Если MAX фонда станет live, ему нужна отдельная подписка на `/max-parkinson/max`.

Текущее состояние:

- `MAX_CHAT_BOT_ID=@se15283646_bot` — судя по префиксу `se`, профиль самозанятого, лимит **2 бота**. Если так, help + текущий бот фонда займут оба слота; третий MAX-бот не появится до профиля организации или профиля тенанта.
- help-бот, созданный сейчас на личном/самозанятом профиле, будет временным: при регистрации АНО его, скорее всего, нельзя перенести, придётся завести нового бота на профиле АНО и провести миграцию пользователей.
- parkinson MAX остаётся на текущем боте (`owner=platform`) до появления профиля фонда. Это не shared: бот отдельный, просто владелец профиля — платформа.

## 6. VK

- Сообщество на тенанта: свой токен, свой Callback API, свой секрет и confirmation.
- Входящий payload содержит `group_id`; проверяем его против аккаунта. Секрет и confirmation — per-account.
- `fondparkinson` становится аккаунтом parkinson; для help создаётся платформенное сообщество «Спутник — ИИ-помощник для НКО».
- Владение сообществом: для Premium — тенант; платформа получает доступ администратора и токен. Если сообщество создаёт платформа, это `owner=platform`, и это компромисс по бренду.
- Токен можно отозвать в любой момент; нужен алерт и процедура перевыпуска.

### Настройка Callback API для help

Текущее состояние: сообщество help — `sputnik_orbita` (id `244044170`), права ключа `messages` и `manage`. В сообществе уже есть callback-сервер на старом общем URL `/v1/care/webhooks/vk`; при запуске `callback` скрипт обновит его на `/vk-help/vk`, а не создаст второй.

Нужны три значения в `.env` (или в файле секрета):

```dotenv
HELP_VK_COMMUNITY_TOKEN=<токен сообщества>
HELP_VK_GROUP_ID=<число из адреса сообщества>
HELP_VK_COMMUNITY_NAME=<короткий адрес без vk.com/>
```

Токен должен иметь права **«Управление сообществом»** и **«Сообщения сообщества»**. Права фиксируются при создании ключа; если `manage` нет, Callback API через API не настроится. Личный пароль и код из SMS не нужны — достаточно community-токена. Владелец сообщества может выдать платформе права администратора; это не заменяет токен. Скрипт настройки также включает «Сообщения сообщества» на уровне сообщества.

Callback URL для help:

```
https://spootnik.online/v1/care/webhooks/vk-help/vk
```

Сначала заведите аккаунт (можно в `mock`, это не включает сеть):

```bash
.venv/bin/python scripts/seed_channels.py --tenant help --providers vk \
    --vk-key vk-help --vk-credentials-ref env:HELP_VK --mode mock
```

Затем `scripts/vk_channel_setup.py` проверяет права, сохраняет секрет/confirmation и создаёт callback-сервер:

```bash
.venv/bin/python scripts/vk_channel_setup.py check --account vk-help
.venv/bin/python scripts/vk_channel_setup.py prepare --account vk-help
# перезапустить API, чтобы он прочитал callback_secret/confirmation из .env
.venv/bin/python scripts/vk_channel_setup.py callback --account vk-help
```

`prepare` сохраняет `callback_secret` и `callback_confirmation`; `callback` только после этого создаёт сервер и включает события. Если запустить `callback` сразу, он сам сделает `prepare` и попросит перезапустить API и повторить команду — это защита от того, что VK пришлёт confirmation раньше, чем API его узнает.

После настройки callback переведите аккаунт в live:

```bash
.venv/bin/python scripts/seed_channels.py --tenant help --providers vk \
    --vk-key vk-help --vk-credentials-ref env:HELP_VK --mode live
```

## 7. Email

- Ящик на тенанта: `privet@spootnik.online` → help, `parkinson@spootnik.online` или домен фонда → parkinson, `{slug}@spootnik.online` → Premium-тенант.
- Один почтовый сервер может обслуживать много ящиков, но ящик — это отдельный `channel_account`, а не общий алиас.
- Входящее: IMAP-воркер на аккаунт; резолв по ящику, а не по `From`.
- Исходящее: `Reply-To` — адрес тенанта; `In-Reply-To`/`References` — для треда; дедуп по `Message-ID`.
- Автоответы, `Precedence: bulk`, `List-Id` игнорируются; вложения в RAG по умолчанию не отдаются.

### Как работает канал

1. `CARE_EMAIL_WORKER_ENABLED=true` запускает IMAP-воркер (`packages/care/email_worker.py`). Он опрашивает только аккаунты в `mode=live` с включённым `tenant_channel`.
2. На первом опросе аккаунт ставит baseline по максимальному UID: старые письма в ящике не отвечаются, обрабатываются только новые. Состояние `UIDVALIDITY`/`last_uid` хранится в `mail_sync_state`.
3. Новое письмо: создаётся/находится профиль по email, тред `(account, email, sender)`, запись `care_messages`, затем тот же RAG/навыки, что у виджета/MAX/VK.
4. Первое письмо от нового адреса получает короткое приветствие плюс ответ; дальше — только ответ. Тема replies: `Re: <тема>`, заголовки треда сохраняются.
5. Копия каждого исходящего письма добавляется в `Sent` (`HELP_MAIL_SENT_FOLDER`). Входящие остаются в INBOX; воркер читает их через `BODY.PEEK[]` и не снимает флаг непрочитанного.
6. Служебные письма-обращения с темой `[Спутник] ...` в тот же ящик не считаются клиентскими и не запускают цикл ответов.

События забора и отправки идут через тот же `_answer_thread`, поэтому **workflow-навык contact-request работает и в почте** (и в MAX/VK): intent, сбор контакта, подтверждение и письмо специалисту — общие.

### Переменные Яндекс Почты

Для `credentials_ref=env:HELP_MAIL`:

```dotenv
HELP_MAIL_ADDRESS=privet@spootnik.online
HELP_MAIL_IMAP_HOST=imap.yandex.ru
HELP_MAIL_IMAP_PORT=993
HELP_MAIL_IMAP_USER=privet@spootnik.online
HELP_MAIL_IMAP_PASSWORD=<пароль приложения>
HELP_MAIL_SMTP_HOST=smtp.yandex.ru
HELP_MAIL_SMTP_PORT=465
HELP_MAIL_SMTP_USER=privet@spootnik.online
HELP_MAIL_SMTP_PASSWORD=<пароль приложения>
HELP_MAIL_SMTP_SECURITY=ssl
HELP_MAIL_FROM_ADDRESS=privet@spootnik.online
HELP_MAIL_FROM_NAME=ИИ-помощник «Спутник»
HELP_MAIL_SENT_FOLDER=Sent
```

В Яндекс Почте нужно включить доступ по IMAP и создать пароль приложения (обычный пароль аккаунта не подходит, если включена 2FA). Пароль в чат не присылать.

### Ограничения первой версии

- Специалист видит диалог в ящике (INBOX + Sent), но автоматические ответы при его ручном вмешательстве не останавливаются: если он ответит клиенту, ассистент продолжит отвечать на следующие письма. Для «взять диалог на себя» нужна отдельная метка/пауза — следующий этап.
- Первый опрос не отвечает на уже лежащие в ящике письма. Если нужен backlog, это отдельное решение и отдельный запуск.
- Копия в Sent добавляется best-effort; если Яндекс сам сохраняет исходящие SMTP-письма, возможны дубли — тогда папку можно отключить.
- Вложения в RAG не передаются; обрабатывается текстовая часть письма.

Перед включением проверить: MX для домена, SPF/DKIM/DMARC, реальный приём письма на ящик. Сейчас `dig MX spootnik.online` пуст, хотя на хосте отвечают Exim/Dovecot; это отдельная задача доставки.

## 8. Premium и онбординг

MAX и VK для тенантов — Premium. Проверка права — на уровне включения `tenant_channel`, а не UI.

### Навык help «Подключение Спутника»

У help до этого не было ни одного навыка. Добавлен workflow-навык `contact-request` с названием «Подключение Спутника» (`scripts/seed_help_skill.py`):

- отвечает на вопросы о платформе по базе знаний и в конце предлагает оставить контакт (`answer_first`);
- собирает телефон/email/MAX/VK/Telegram, подтверждает и отправляет краткое резюме с полным диалогом на `privet@spootnik.online`;
- срабатывает на «подключить», «внедрить», «демо», «сколько стоит», «тариф», «заявка», «сотрудничество»;
- работает одинаково в виджете, MAX, VK и почте: workflow выполняется в общем `_answer_thread`, а не в конкретном транспорте.

Проверка: `GET /admin/skills` показывает `contact-request` у help; для локальной БД навык уже заведён.

Чек-лист подключения (пока вручную через API/CLI, позже — консоль оператора):

1. Тенант подтверждает юрлицо/профиль: MAX — организация или ИП; VK — сообщество; email — домен/ящик.
2. Создаётся бот/сообщество/ящик. Для MAX — модерация.
3. Токен/доступ передаётся платформе и кладётся в секрет; в БД — только `credentials_ref`.
4. Создаются `channel_account` и `tenant_channel`.
5. Настраивается вебхук, проверяется секрет/`group_id`/confirmation.
6. Тест: входящее → правильный тенант, ответ уходит, `care_messages` пишется с `account_id`.
7. Канал включается; в консоли виден статус, последний вебхук, ошибки. Для нового тенанта отдельно включите `care_settings.enabled` (в кабинете или `--enable-care`), иначе бот промолчит.

Кто что делает:

| Шаг | Платформа | Тенант |
|---|---|---|
| Профиль MAX / сообщество VK / домен | Помогает, проверяет | Владеет и верифицирует |
| Создание бота/сообщества | Может сделать как админ | Или создаёт сам |
| Токен | Хранит, ротирует | Может отозвать |
| Контент и база знаний | Настраивает кабинет | Отвечает за содержание |
| Модерация и инциденты | Мониторит, блокирует при нарушении | Устраняет причину |

До появления UI консоли оператора нужен внутренний API/CLI: список аккаунтов, создание, проверка, включение, отключение, ротация секрета.

## 9. Миграция

### help

1. Новый MAX-бот (создаёт владелец платформы; пока профиль личный/самозанятый, `owner=platform`). Локально аккаунт `max-help` уже заведён в `mock`, токен — в `.secrets/max-help.env`; live включается после деплоя и установки вебхука.
2. `privet@spootnik.online` как отдельный email-аккаунт.
3. Платформенное VK-сообщество как отдельный VK-аккаунт.
4. `care_settings.intro_text` и `welcome_text` — платформенные: глобальный `DEFAULT_INTRO` описывает фонд «Движение — жизнь» и для help не подходит.
4. После регистрации АНО — новый бот на профиле АНО и миграция пользователей; текущий бот работает как переходный с объявлением.

### parkinson

1. VK `fondparkinson` — сразу отдельный аккаунт (`owner=tenant`, доступ у платформы).
2. MAX — текущий бот (`owner=platform`) до появления профиля фонда.
3. Когда фонд заведёт профиль: новый бот, объявление в старом, ссылка/QR на новый, период параллельной работы. 58 текущих MAX-тредов остаются в старом боте; пользователи начинают новый диалог.
4. Перенос бота между профилями не планируем: считаем, что это новый бот.

### ognivo

По тому же чек-листу, когда появится Premium/профиль.

### Автоматический bootstrap при старте

`apps/api/app/bootstrap.py` выполняется в `lifespan` до запуска воркеров:

- если задан `CARE_LEGACY_TENANT_SLUG` или старый `CARE_DEFAULT_TENANT_SLUG` (`parkinson`), создаёт legacy-аккаунты MAX/VK из глобальных `MAX_*`/`VK_*` и бэкфиллит `account_id`;
- при `CARE_CHANNELS_BOOTSTRAP=true` дополнительно регистрирует help-аккаунты MAX/VK из `HELP_MAX_*`/`HELP_VK_*`, создаёт help `care_settings` и навык «Подключение Спутника», если их ещё нет;
- существующие аккаунты и настройки не перезаписывает.

Это нужно, чтобы при первом деплое dedicated-модели старые live-каналы не остались без аккаунтов. После миграции `CARE_LEGACY_TENANT_SLUG`/`CARE_DEFAULT_TENANT_SLUG` можно убрать.

### Команды (текущий этап)

```bash
# parkinson: текущий MAX из env и fondparkinson, с переносом account_id
.venv/bin/python scripts/seed_channels.py --tenant parkinson --backfill

# help: новый MAX-бот, токен пока в .secrets/max-help.env, режим mock
.venv/bin/python scripts/seed_channels.py --tenant help --providers max \
    --max-key max-help --max-credentials-ref env:HELP_MAX --mode mock --enable-care

# проверить план без записи
.venv/bin/python scripts/seed_channels.py --tenant help --providers max --dry-run
```

Вебхуки после регистрации аккаунта:

- MAX: `https://<домен>/v1/care/webhooks/max-help`
- VK: `https://<домен>/v1/care/webhooks/vk-help`

До включения live-режима бот можно держать в `mode=mock`: сообщения не уходят в сеть, но маршрутизация и тесты работают.

Формат файла секрета (`.secrets/max-help.env` или `.json`, `chmod 600`). Поддерживаются оба:

```dotenv
# .env-формат: суффикс ключа определяет поле
HELP_MAX_BOT_TOKEN=<токен MAX-бота>
HELP_MAX_WEBHOOK_SECRET=<секрет вебхука>
HELP_MAX_BOT_USERNAME=id<ИНН>_bot
```

```json
{
  "token": "<токен MAX-бота>",
  "webhook_secret": "<секрет вебхука>",
  "bot_username": "id<ИНН>_bot"
}
```

Для VK — `token`, `callback_secret`, `callback_confirmation`, `group_id`, `community_name`.

### Данные

- Backfill `account_id` для существующих `care_threads`/`care_messages`: parkinson MAX → текущий аккаунт, parkinson VK → `fondparkinson`.
- `care_link_tokens` без `account_id` — legacy; новые создаются с аккаунтом.
- `CARE_DEFAULT_TENANT_SLUG` удалён из `config.py` и маршрутизации; `thread_by_external_any` остался только как legacy-метод для тестов/админки и в маршрутизации не используется. Глобальные `MAX_*`/`VK_*` остаются fallback для `credentials_ref=env:MAX|env:VK`, пока parkinson не перейдёт на файловые секреты.

## 10. Безопасность

- Токены и пароли — только в секретах (`.secrets/` или менеджер секретов); в БД — `credentials_ref`. В логи, UI и git секреты не попадают.
- У каждого аккаунта свой вебхук-секрет; VK — свой confirmation.
- Тенант не видит токен в кабинете; видит статус и адрес. Токен может отозвать — платформа получает алерт.
- Ротация токена — операция оператора; после неё старый токен отзывается.
- Удаление тенанта: отключить аккаунты, отозвать токены, удалить данные по процедуре.

## 11. Наблюдаемость

На аккаунт:

- статус (`draft`/`moderation`/`active`/`disabled`/`error`);
- последний успешный вебхук и возраст события;
- 401/403/429, ошибки отправки;
- количество входящих и исходов;
- для MAX — статус модерации; для VK — валидность токена; для email — доступность IMAP.

Алерты: модерация отклонена, токен отозван, вебхук не приходит N минут, рост ошибок, аккаунт активен, но трафика нет.

## 12. Тесты

- Резолвер: `account_key` → тенант; неизвестный/выключенный аккаунт → 404, RAG не вызывается.
- Безопасность: неверный секрет; чужой `group_id`; confirmation чужого сообщества.
- Изоляция: один `external_id` в двух аккаунтах → два треда, ответы не пересекаются; отключение одного аккаунта не влияет на другой.
- Ссылки: личный токен ведёт в свой аккаунт; просроченный/использованный не работает.
- Email: ящик A не отвечает от имени B; `Reply-To` и `Message-ID` сохраняются.
- Миграция: backfill `account_id`; старые треды не теряются.

## 13. Решения и открытые вопросы

Зафиксировано 11.12.2026:

- shared-боты не используем; только dedicated;
- help получает нового MAX-бота, его создаёт владелец платформы; пока АНО в процессе регистрации, профиль временный;
- parkinson MAX остаётся на текущем боте (`owner=platform`), пока фонд не заведёт свой профиль; VK фонда — dedicated сразу;
- MAX и VK для тенантов — Premium; консоль оператора появится позже, до неё — CLI/API.

Открытые вопросы:

1. Тип текущего MAX-профиля: самозанятый (2 бота) или организация (5). От этого зависит, сколько ботов можно завести до регистрации АНО.
2. help-бот на личном профиле: как объяснить владельца в карточке бота; когда переезд на профиль АНО.
3. Email для мелких НКО: база или Premium; кто владелец ящика и домена.
4. Premium-пакет: что входит, как считается, когда появляется консоль оператора.
5. Дата переезда parkinson MAX на профиль фонда.
6. Владение VK-сообществами Premium-тенантов: тенант или платформа.
