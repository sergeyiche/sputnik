# Ребрендинг: «ИИ-ассистент» → «ИИ-помощник»

Дата: 07.12.2026
Статус: инвентарь, решение по SEO и объём не согласованы
Связанные документы: [seo-promotion-strategy-2026-12-03.md](seo-promotion-strategy-2026-12-03.md), [vk-community-setup.md](vk-community-setup.md)

## 1. Масштаб

**108 вхождений в 29 файлах** (без `data/backups`, `versions/`, `.venv`, `node_modules`).

| Группа | Файлы | Вхождений | Характер |
|---|---|---|---|
| Публичные страницы | `apps/landing/index.html` (18), `nko/index.html` (12), `keys/dvizhenie-zhizn/index.html` (11), `onboarding/index.html` (2), `sample-site/index.html` (1) | 44 | витрина, SEO |
| Письма, PDF, уведомления | `packages/integrations/mailtrap/emails.py` (5), `client.py` (1), `packages/platform/sandbox_pdf.py` (3), `apps/api/.../platform.py` (1) | 10 | транзакционные тексты |
| Промпты и база знаний | `data/tenants/help/prompt_default.md` (2), `data/tenants/help/knowledge*` (4), `data/tenants/parkinson/...` (1), `data/knowledge/*` (4) | 11 | поведение бота |
| Демо-данные | `packages/platform/store.py` (4), `apps/api/app/config.py` (1) | 5 | тексты демо-тенанта |
| Документы | `seo-promotion-strategy` (19), `landing-modernization-plan` (5), `target-ngo-list` (4), `PRESS_RELEASE.md` (2), `README.md` (1), прочие docs (6) | 38 | внутренние |

## 2. Правила

1. **Брендовые формулировки — «ИИ-помощник».** «Спутник — ИИ-помощник для НКО», «ИИ-помощник фонда …». Это же уходит в новое сообщество VK.
2. **SEO — не выжигать синоним.** «ИИ-ассистент для НКО» — реальный поисковый спрос ([seo-promotion-strategy](seo-promotion-strategy-2026-12-03.md), §1–2). Предлагаю: в `<title>`/`description`/H1 — «ИИ-помощник», а «ИИ-ассистент» оставить синонимом в meta-keywords, в тексте статьи-глоссария («ИИ-ассистент = ИИ-помощник») и в одном абзаце лендинга. Иначе теряем вход из поиска.
3. **Промпты — только через новую версию.** `prompt_default.md` help-тенанта и база знаний меняются версией промпта (`data/tenants/help/prompts/versions/`), чтобы откат был возможен. Ин-плейс правка живого промпта — нет.
4. **Архив не трогаем.** `data/**/versions/*`, `data/backups/*`, `docs/review-*`, `docs/p0-*`, старые планы — исторические документы.

## 3. Фазы

| Фаза | Что | Проверка |
|---|---|---|
| 1 | Лендинг (5 HTML): hero, мета, FAQ, кейс | визуальная проверка страниц, `curl` title/description |
| 2 | Письма и PDF (mailtrap, sandbox_pdf, platform.py) | `pytest tests/unit/test_mailer_attachments.py`, превью писем |
| 3 | help-тенант: промпт новой версией + БЗ | тест-вопросы из `docs/landing-help-kb-tests-2026-12-02.md` |
| 4 | Документы и PRESS_RELEASE | вычитка |

## 4. Что нужно решить

1. Оставляем ли «ИИ-ассистент» синонимом в SEO (рекомендую да) или вычищаем полностью.
2. Меняем ли самоназвание бота в промпте help-тенанта — это влияет на ответы демо-виджета на spootnik.online.
3. Порядок: сначала VK-сообщество (тексты уже в новой формулировке), потом фазы 1–4, или наоборот.
