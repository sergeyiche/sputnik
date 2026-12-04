# Фаза 0: что сделано и как выкатить (2026-12-04)

## Изменения в репозитории

### Лэндинг (`apps/landing/index.html`)
- `<link rel="canonical">`, og:image (1200×630) + размеры, twitter:card, favicon
  (ico/svg/apple-touch), theme-color.
- JSON-LD: Organization + WebSite + SoftwareApplication (3 оффера) + FAQPage (9 вопросов) —
  проверен парсером.
- Исправлены опечатки FAQ («конкретных задач», «в зависимости», ответ про мессенджеры).
- Закомментированный блок Яндекс.Метрики + `METRIKA_ID`/`trackGoal()` в скрипте;
  цели уже вызываются: `demo_click`, `snippet_copy`, `form_submit`.

### Новые файлы
| Файл | Назначение |
|---|---|
| `apps/landing/robots.txt` | Управление индексацией (закрыты /onboarding/, /console/, /admin/, /v1/) |
| `apps/landing/sitemap.xml` | Карта сайта (главная; пополнять при появлении страниц хаба) |
| `apps/landing/404.html` | Оформленная страница 404 (noindex) |
| `apps/landing/favicon.svg/.ico/-16/-32/apple-touch-icon.png` | Фавиконки из оранжевого знака |
| `apps/landing/og-image.jpg/.png` | OG-картинка 1200×630 (jpg 46 КБ — использовать в соцсетях) |
| `docs/metrika-setup.md` | Пошаговое подключение Метрики и целей |

### Онбординг (`apps/landing/onboarding/index.html`)
- `noindex, nofollow` + meta description.

### nginx в контейнере виджета (`apps/widget/nginx.conf`)
- gzip для текстовых типов; `/onboarding/` закрыт X-Robots-Tag;
- настоящий 404: `try_files $uri $uri/ =404` + `error_page 404 /404.html` (внутренний файл).

### Внешний nginx VPS (`deploy/nginx-spootnik.online.conf`)
- www.spootnik.online → 301 на apex (отдельный server-блок);
- HSTS; gzip на прокси (`gzip_proxied any` + `Accept-Encoding ""` к upstream).

## Порядок выката

1. **Проверить локально:** `docker compose build widget && docker compose up -d widget`
   (или штатный пайплайн деплоя `scripts/deploy.sh`). Проверить:
   - `curl -s https://spootnik.local:8080/robots.txt` → текст;
   - `curl -s -o /dev/null -w "%{http_code}" https://spootnik.local:8080/no-such-page/` → 404;
   - `curl -s https://spootnik.local:8080/ | grep -c 'application/ld+json'` → 1;
   - favicon и og-image отдаются (200).
2. **VPS:** обновить `/etc/nginx/vhosts/spootnik/nginx-spootnik.online.conf` версией из
   `deploy/`, затем `nginx -t && systemctl reload nginx`.
3. **Проверить прод** (https://spootnik.online):
   - `/robots.txt` — текст, `/sitemap.xml` — XML, `/random-path/` — 404,
     `www.` — 301, ответ сжат (curl -I с Accept-Encoding).
4. **Метрика:** создать счётчик и подставить ID по `docs/metrika-setup.md`.
5. **Вебмастер + GSC:** подтвердить права, загрузить sitemap, включить IndexNow, регион РФ.

## Осталось сделать вручную (не код)

- [ ] Счётчик Метрики (ID) + цели в интерфейсе
- [ ] Яндекс Вебмастер: права, sitemap, регион, IndexNow
- [ ] Google Search Console: права, sitemap
- [ ] Яндекс Бизнес: карточка организации «Спутник»
- [ ] Решение по домену spootnik.ru (сейчас не отвечает; сниппеты в README/PLAN ссылаются на .ru) —
      P2 из стратегии
- [ ] Счётчики воронки в БД (п. 18 бэклога модернизации) — бэкенд-задача; до неё данные даёт
      Метрика
