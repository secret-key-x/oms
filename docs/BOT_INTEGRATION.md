# Підключення бота до OMS

Підійде будь-який Telegram-бот, на будь-якій мові. Система токена бота **не знає** і сама в Telegram не пише:

```
OMS ──(підписаний webhook, JSON)──▶ ваш бот ──(Bot API)──▶ людина в Telegram
OMS ◀──(Integration API)────────── ваш бот      (учасники, прив'язка Telegram, код входу)
```

## 1. Налаштування сервера

1. У `.env` задайте `SECRETS_KEY` (згенеруйте: `docker compose exec app python -m app.cli gen-secrets-key`) і `PUBLIC_BASE_URL` (адреса сайту, потрібна для кнопок-посилань).
2. Має працювати контейнер `worker` (`docker compose up -d` запускає його разом із рештою): саме він надсилає webhook і перевіряє дедлайни.
3. На сайті: **Інтеграції → Додати webhook**. Вкажіть адресу вашого бота й за потреби події. Секрет `whsec_...` показується один раз, збережіть його в налаштуваннях бота. Кнопка «Тест» надсилає подію `ping`.

Для розробки (бот на localhost або в docker-мережі) увімкніть `WEBHOOK_ALLOW_PRIVATE=true`. У проді тримайте `false`: інакше адреси у внутрішній мережі блокуються (захист від SSRF).

## 2. Що приходить на бота

`POST` на вашу адресу, `Content-Type: application/json`. Заголовки:

| Заголовок | Значення |
|---|---|
| `X-OMS-Event` | тип події, напр. `task.assigned` |
| `X-OMS-Event-Id` | унікальний id події (такий самий у JSON, поле `id`) |
| `X-OMS-Delivery` | id спроби доставки |
| `X-OMS-Attempt` | номер спроби, 1 для першої |
| `X-OMS-Timestamp` | unix-час відправки, секунди |
| `X-OMS-Signature` | `sha256=` + HMAC-SHA256 від рядка `"{timestamp}.{сире тіло}"` із вашим секретом |

Тіло (`version: 1`; нові поля можуть лише додаватись):

```json
{
  "version": 1,
  "id": "0b7c6a3e-...",
  "type": "task.assigned",
  "created_at": "2026-12-01T09:00:00Z",
  "organization": {"id": "...", "slug": "my-org"},
  "recipient": {
    "user_id": "...", "name": "Дацюк Гордій",
    "telegram_id": 123456789, "telegram_username": "gordiy_1030", "telegram_linked": true
  },
  "message": {
    "title": "Нове завдання",
    "text": "Вам призначено завдання «Зустріч із ветераном». Дедлайн: 05.12.2026 18:00.",
    "url": "https://oms.example.com/tasks/..."
  },
  "data": {
    "task": {"id": "...", "title": "...", "status": "pending_acceptance", "priority": "normal",
             "deadline": "2026-12-05T16:00:00+00:00", "url": "...", "parent_task_id": null},
    "actor": {"user_id": "...", "name": "Лова Голова"},
    "note": null, "step": null
  }
}
```

- Одна подія це один одержувач. Якщо подія стосується кількох людей, прийдуть окремі webhook.
- `message.text` це готовий простий текст українською: його можна надсилати як є. `data` потрібна, якщо хочете будувати власні повідомлення чи кнопки.
- За замовчуванням (опція «лише прив'язаним») webhook приходить тільки тим, чий Telegram прив'язано й хто не вимкнув сповіщення в бот. Тоді `telegram_id` завжди заповнений.

### Типи подій

| `type` | Коли |
|---|---|
| `task.assigned` / `task.unassigned` | призначено на завдання / знято |
| `task.accepted` / `task.declined` | виконавець прийняв / відхилив (`data.note` це причина) |
| `task.deadline_reminder` | за 24 год і за 2 год до дедлайну (`data.step`: `r24`, `r2` за замовчуванням або `m:<хвилин до дедлайну>` для власних нагадувань) |
| `task.overdue` | дедлайн минув і ще раз через 12 год (`data.step`: `overdue`, `overdue_repeat` або `o:<хвилин після дедлайну>`); для критичних також голові відділу, а через 12 год ще й Голові організації |
| `task.subtask_done` | виконано підзавдання (куратору) |
| `task.needs_help` | виконавець просить допомоги |
| `task.submitted` | завдання здано, очікує перевірки |
| `task.approved` / `task.rejected` | результат підтверджено / повернуто на доопрацювання |
| `task.cancelled` / `task.reopened` | скасовано / відкрито знову |
| `task.deadline_changed` | змінено дедлайн |
| `task.curator_assigned` | вас призначили куратором |
| `task.department_assigned` | Голова організації обрав ваш відділ виконавцем завдання чи підзавдання: призначте людину (отримує голова відділу) |
| `task.call_requested` | критичне завдання прострочено: сигнал для **вашої** телефонії (OMS сам не дзвонить) |
| `birthday.today` | у Голови організації: привітати з днем народження |
| `announcement` | оголошення керівництва |
| `ping` | тест із сайту |

## 3. Перевірка підпису (обов'язково)

Перевіряйте підпис і час, інакше будь-хто, хто знає адресу, зможе надсилати вашому боту підроблені події.

```python
import hashlib, hmac, time

def verify(secret: str, timestamp: str, signature: str, body: bytes, tolerance: int = 300) -> bool:
    try:
        ts = int(timestamp)
    except (TypeError, ValueError):
        return False
    if abs(time.time() - ts) > tolerance:      # захист від повторного відтворення
        return False
    expected = "sha256=" + hmac.new(secret.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature or "")
```

Підписується **сире тіло** запиту, а не перекодований JSON.

## 4. Приклад: FastAPI + aiogram 3

```python
import json
from fastapi import FastAPI, HTTPException, Request
from aiogram import Bot
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

SECRET = "whsec_..."          # із сайту, Інтеграції
bot = Bot("ТОКЕН_ВАШОГО_БОТА")
app = FastAPI()
seen: set[str] = set()        # у проді: Redis/БД з TTL

@app.post("/oms-webhook")
async def oms_webhook(request: Request):
    body = await request.body()
    if not verify(SECRET, request.headers.get("X-OMS-Timestamp", ""), request.headers.get("X-OMS-Signature", ""), body):
        raise HTTPException(401)
    event = json.loads(body)
    if event["id"] in seen:                       # OMS може повторити доставку: відповідайте 200 і ігноруйте дубль
        return {"ok": True}
    seen.add(event["id"])
    if event["type"] == "ping":
        return {"ok": True}
    tg_id = event["recipient"]["telegram_id"]
    if tg_id:
        msg = event["message"]
        kb = None
        if msg["url"].startswith("https://"):     # inline-кнопка-посилання вимагає абсолютного https
            kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="Відкрити", url=msg["url"])]])
        await bot.send_message(tg_id, f"{msg['title']}\n{msg['text']}", reply_markup=kb)
    return {"ok": True}
```

Відповідайте швидко (до 10 секунд). Довгі дії робіть у фоні.

## 5. Повтори та помилки

| Ваша відповідь | Що робить OMS |
|---|---|
| `2xx` | доставлено |
| `4xx`, крім 408/425/429 | остаточна помилка, повторів немає (помилка в налаштуванні) |
| `5xx`, `408`, `425`, `429`, таймаут, мережева помилка | повтор через 30 с, 2 хв, 10 хв, 30 хв, 2 год, 6 год, 12 год (усього 8 спроб) |

Редіректи не виконуються. Невдалі доставки видно на сторінці «Інтеграції», там же кнопка «Повторити». Дедуплікація на боці бота за полем `id` обов'язкова: якщо ви відповіли, але відповідь не дійшла, подію буде надіслано ще раз.

## 6. Учасники, прив'язка Telegram і вхід на сайт (Integration API)

Ключ створюється в **Налаштування → API-ключі** (`Authorization: Bearer oms_...`). Інтерактивна документація на `/api/docs`.

1. **Додати людину:** `POST /api/integration/v1/members` з `telegram_id`, `first_name`, `last_name` (і за потреби `telegram_username`, `birth_date`, `group_name`). Якщо бот знає `telegram_id`, профіль одразу прив'язаний. Завжди передавайте `telegram_id` або `external_id`.
2. **Прив'язка через код** (для людей, доданих без ID): Голова організації або бот викликає `POST /members/{id}/link-code`, людина вводить код у боті, бот викликає `POST /links/confirm` з `telegram_id` і кодом.
3. **Вхід на сайт:** людина тисне «Увійти» в боті, бот викликає `POST /login-codes` з `telegram_id` і показує код (діє 5 хв), людина вводить його на сторінці входу.
4. Голова організації може також вказати Telegram ID вручну на сторінці «Команда».

## 7. Mini App (за бажанням)

Додайте боту кнопку з `web_app` на адресу сайту. Для входу сервер перевіряє підпис `initData` токеном бота: задайте `TELEGRAM_BOT_TOKEN` (кілька ботів через кому). Це єдине місце, де OMS потрібен токен, і лише для перевірки підпису.

## 8. Безпека

- Сайт має працювати по HTTPS, адреса бота теж.
- Секрет не логуйте й не комітьте. Щоб замінити його, видаліть webhook і створіть новий.
- Секрети зберігаються зашифрованими (Fernet, `SECRETS_KEY`). Втрата ключа означає, що webhook треба створити заново.
