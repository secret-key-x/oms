# Структура проєкту OMS

Модульний моноліт на Python: один застосунок FastAPI, одна база PostgreSQL, один фоновий воркер. Інтерфейс серверний (Jinja2 + HTMX, мінімум JavaScript), одна кодова база обслуговує сайт, PWA і Telegram Mini App.

## 1. Процеси під час роботи

| Контейнер | Команда | Що робить |
|---|---|---|
| `db` | PostgreSQL 16 | Єдине сховище: дані, сесії, черги (outbox), журнал |
| `app` | `alembic upgrade head && uvicorn app.main:app` | Сайт, REST API для бота, приймач вхідних webhook |
| `worker` | `python -m app.worker` | Чотири цикли: доставка webhook на бота, обробка вхідних подій, Web Push, планувальник (нагадування, дні народження, прибирання) |

Redis не використовується: черги живуть у PostgreSQL (`FOR UPDATE SKIP LOCKED`), тому воркерів можна запускати кілька.

## 2. Дерево каталогів

```
oms/
├── Dockerfile, docker-compose.yml     збірка й запуск (db, app, worker)
├── alembic.ini, migrations/           міграції БД (5 штук: 0001 … 0005)
├── requirements.txt, requirements-dev.txt, pytest.ini
├── .env.example                       усі змінні оточення з поясненнями
├── README.md                          запуск, швидкий старт, відхилення від ТЗ
├── docs/                              документація (див. розділ 6)
├── scripts/                           допоміжні скрипти (loadcheck, vendor_assets)
├── app/                               увесь застосунок
│   ├── main.py                        створення FastAPI, middleware, підключення маршрутів
│   ├── worker.py                      фоновий воркер
│   ├── cli.py                         команди: create-org, create-api-key, gen-secrets-key, gen-vapid-keys
│   ├── core/                          наскрізна інфраструктура без бізнес-логіки
│   ├── models/                        моделі SQLAlchemy (22 таблиці)
│   ├── modules/                       бізнес-логіка, по модулях
│   └── web/                           HTTP-шар: маршрути, шаблони, статика
└── tests/                             тести (чиста логіка + інтеграційні)
```

### app/core: інфраструктура

| Файл | Призначення |
|---|---|
| `config.py` | Налаштування з environment (pydantic-settings) |
| `db.py` | Асинхронний рушій і фабрика сесій (SQLAlchemy 2.0, asyncpg) |
| `errors.py` | `DomainError(code, status)`: очікувані бізнес-помилки |
| `i18n.py` | Тексти помилок і підтверджень українською |
| `security.py` | Коди, API-ключі, паролі (argon2id), перевірка підпису Telegram `initData` |
| `normalize.py` | Нормалізація Telegram username і дат (формати ДД.ММ.РРРР тощо) |
| `ratelimit.py` | Ковзне вікно в пам'яті процесу |

### app/models: таблиці (22)

| Файл | Таблиці |
|---|---|
| `org.py` | `organizations`, `users`, `telegram_accounts`, `one_time_codes` |
| `departments.py` | `departments`, `department_memberships` |
| `tasks.py` | `tasks` (підзавдання це завдання з `parent_task_id`), `task_assignments`, `task_comments` |
| `projects.py` | `projects` |
| `platform.py` | `sessions`, `api_keys`, `audit_logs`, `idempotency_keys` |
| `notifications.py` | `notifications`, `notification_settings`, `webhook_endpoints`, `webhook_deliveries` |
| `integrations.py` | `inbound_endpoints`, `inbound_events`, `push_subscriptions`, `push_deliveries` |
| `base.py` | Базові класи, мітки часу, `utcnow()` |

Усі таблиці мають `organization_id`; зв'язки між користувачами, відділами й завданнями захищені складеними зовнішніми ключами `(organization_id, id)`.

### app/modules: бізнес-логіка

Кожен модуль це `service.py` (дії з БД і перевіркою прав) та, де потрібно, файли з **чистими функціями без БД**, які тестуються окремо.

| Модуль | Файли | Відповідальність |
|---|---|---|
| `permissions` | `policy.py` | Усі права в одному місці (чисті функції): відділи, учасники, завдання, проєкти, аналітика, журнал |
| `auth` | `service.py` | Вхід кодом з бота, паролем (Голова), через Telegram `initData`; сесії; CSRF-токен |
| `members` | `service.py` | Учасники, upsert, прив'язка Telegram (у т. ч. вручну), відділ, деактивація |
| `departments` | `service.py` | Відділи, голова відділу |
| `tasks` | `rules.py`, `service.py` | **Становий автомат завдань** (чиста логіка), виконавці, підзавдання, коментарі, історія, списки |
| `projects` | `rules.py`, `service.py` | Проєкти, Kanban-дошка, допустимі переміщення карток, стан проєкту, шаблони |
| `dashboard` | `calendar_utils.py`, `service.py` | Головна панель за ролями, календар |
| `analytics` | `helpers.py`, `service.py` | Показники, графіки, CSV (безпечний) |
| `notifications` | `events.py`, `reminders.py`, `service.py`, `scheduler.py` | Події й тексти, outbox-розсилка, кроки нагадувань, дні народження, прибирання |
| `webhooks` | `signing.py`, `urls.py`, `outcome.py`, `crypto.py`, `service.py`, `delivery.py` | **Вихідні** webhook на бота: підпис, захист від SSRF, повтори, шифрування секретів |
| `inbound` | `logic.py`, `service.py` | **Вхідні** webhook: приймання, правила «подія → дія», шаблони |
| `push` | `vapid.py`, `sender.py`, `service.py` | Web Push |
| `integration_api` | `router.py`, `schemas.py`, `deps.py`, `idempotency.py` | REST API для вашого бота |
| `api_keys` | `service.py` | Ключі API (зберігається лише хеш) |
| `audit` | `service.py`, `labels.py`, `viewer.py` | Журнал дій, підписи подій, перегляд |
| `birthdays` | `settings.py` | Налаштування нагадувань про дні народження |

### app/web: HTTP-шар

| Каталог/файл | Призначення |
|---|---|
| `deps.py`, `templating.py` | Залежності (сесія, CSRF), фільтри Jinja2, спільний контекст сторінок |
| `routes_*.py` | Маршрути за розділами: `auth`, `org` (відділи, команда, налаштування), `tasks`, `projects`, `dashboard` (календар), `notifications` (+оголошення), `integrations`, `hooks` (публічний приймач), `analytics`, `audit`, `push`, `pwa` |
| `templates/` | 20 шаблонів Jinja2; `base.html` задає навігацію (бічна на ПК, нижня на телефоні) |
| `static/app.css` | Єдина таблиця стилів (світла й темна теми) |
| `static/app.js` | Тема, підтвердження дій, реєстрація service worker, кнопка «Встановити», Web Push |
| `static/board.js` | Перетягування карток на Kanban-дошці |
| `static/telegram.js` | Mini App: вхід через `initData`, тема Telegram, кнопка «Назад» |
| `static/sw.js`, `manifest.webmanifest`, `offline.html`, `icons/` | PWA |

### tests

| Каталог | Що перевіряє | Потрібна БД |
|---|---|---|
| `tests/test_*.py` (114 функцій, ~172 перевірки з параметрами) | Права, станові автомати, підписи, SSRF, нормалізація, шаблони сторінок, календар, VAPID | ні |
| `tests/integration/` (106 тестів) | Повні сценарії через HTTP: права, ізоляція організацій, завдання, проєкти, сповіщення, webhook, планувальник, аналітика, журнал, push, відповідність міграцій моделям | так (`TEST_DATABASE_URL`) |

## 3. Шари та правила залежностей

```
web/routes_*  ──►  modules/*/service  ──►  models + core
                        │
                        └──►  modules/*/rules, policy, logic (чисті функції)
```

1. **Маршрут** лише читає запит, викликає сервіс і віддає шаблон або редирект. Бізнес-логіки в ньому немає.
2. **Сервіс** перевіряє права через `permissions/policy.py` і працює з БД. Транзакцію коммітить маршрут.
3. **Чисті модулі** (`rules.py`, `policy.py`, `logic.py`, `helpers.py`, `events.py`…) не імпортують БД і мережу, тож повністю покриті швидкими тестами.
4. Залежності спрямовані в один бік: `tasks` не знає про `projects`; `projects` викликає `tasks.service`, а не навпаки. Сповіщення викликаються з сервісів через `notifications.service`, який нічого не знає про завдання.

## 4. Наскрізні принципи

- **Багатоорендність:** `organization_id` у кожному запиті й складені FK. Чужі об'єкти повертають 404.
- **Права лише на сервері:** інтерфейс лише ховає недоступне. Кнопки на дошці й сторінці завдання будуються з тих самих функцій, що й перевірка.
- **Outbox:** сповіщення, події для бота й push записуються в ту саму транзакцію, що й зміна, а відправляє воркер.
- **Журнал дій:** кожна зміна пише `audit_logs` у ту саму транзакцію; тест не дає додати подію без людського підпису.
- **Секрети:** паролі (argon2id), API-ключі та токени вхідних webhook зберігаються хешем, секрети вихідних і вхідних webhook зашифровані (Fernet, `SECRETS_KEY`).
- **Помилки:** `DomainError(code)`; текст береться з `i18n.ERRORS`, у URL потрапляє лише код.

## 5. Як додати нове

| Задача | Що зробити |
|---|---|
| Нова таблиця | Модель в `app/models/`, імпорт у `app/models/__init__.py`, ручна міграція в `migrations/versions/` (тест `test_migrations` порівнює її з моделями) |
| Нова дія з аудитом | `audit.record(...)` у сервісі + підпис у `modules/audit/labels.py` (тест нагадає, якщо забули) |
| Нова подія сповіщення | Тип і текст у `notifications/events.py`, виклик `emit` або `emit_task_event` |
| Нове право | Функція в `permissions/policy.py` + тест у `tests/test_policy.py` |
| Нова сторінка | Маршрут у `app/web/routes_*.py`, шаблон, пункт меню в `base.html`, рендер-тест у `tests/test_templates.py` |

## 6. Документація

| Файл | Зміст |
|---|---|
| `README.md` | Запуск, налаштування, огляд етапів, відхилення від ТЗ |
| `docs/STRUCTURE.md` | Цей файл: структура й архітектура |
| `docs/DONE.md` | Що реалізовано |
| `docs/TODO.md` | Що ще не реалізовано й відомі обмеження |
| `docs/BOT_INTEGRATION.md` | Підключення бота: webhook, підпис, приклад коду, Integration API |
| `docs/INBOUND_WEBHOOKS.md` | Вхідні webhook і правила |
| `docs/PROJECTS.md` | Проєкти й Kanban-дошка для користувачів |
