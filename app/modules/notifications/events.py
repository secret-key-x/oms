"""Типи подій, тексти повідомлень і формат JSON для бота. Чисті функції без БД."""
import datetime as dt

from app.modules.notifications.reminder_rules import human_minutes

EVENT_LABELS = {
    "task.assigned": "Призначено завдання",
    "task.unassigned": "Знято із завдання",
    "task.accepted": "Завдання прийнято",
    "task.declined": "Завдання відхилено",
    "task.deadline_reminder": "Наближається дедлайн",
    "task.overdue": "Завдання прострочено",
    "task.subtask_done": "Підзавдання виконано",
    "task.needs_help": "Потрібна допомога",
    "task.submitted": "Очікує перевірки",
    "task.approved": "Результат підтверджено",
    "task.rejected": "Повернуто на доопрацювання",
    "task.cancelled": "Завдання скасовано",
    "task.reopened": "Завдання відкрито знову",
    "task.deadline_changed": "Змінено дедлайн",
    "task.curator_assigned": "Призначено куратором",
    "task.call_requested": "Критичне: потрібен дзвінок",
    "project.lead_assigned": "Призначено керівником проєкту",
    "birthday.today": "День народження",
    "announcement": "Оголошення керівництва",
    "meeting.created": "Нове опитування часу",
    "meeting.finalized": "Час зустрічі обрано",
# >>> dept-assignee:label
    "task.department_assigned": "Завдання доручено відділу",
# <<< dept-assignee:label
}
EVENT_TYPES = tuple(EVENT_LABELS)
PING = "ping"
PAYLOAD_VERSION = 1
MAX_TITLE, MAX_TEXT, MAX_NOTE = 200, 1000, 300


def _clip(value: str | None, limit: int) -> str:
    value = " ".join((value or "").split())
    return value if len(value) <= limit else value[: limit - 1] + "…"


def render_message(event: str, *, title: str = "", actor: str | None = None, note: str | None = None,
                   deadline: str | None = None, step: str | None = None) -> tuple[str, str]:
    """Повертає (заголовок, текст) українською, простий текст без розмітки: бот сам вирішує, як показати."""
    t, a, n = _clip(title, 120), actor or "система", _clip(note, MAX_NOTE)
    why = f" Причина: {n}" if n else ""
    if event == "announcement":
        return _clip(title, MAX_TITLE), _clip(note, MAX_TEXT)
    if event == "birthday.today":
        return "День народження", f"Привітати з днем народження: {t}."
    msg: dict[str, tuple[str, str]] = {
        "task.assigned": ("Нове завдання", f"Вам призначено завдання «{t}»." + (f" Дедлайн: {deadline}." if deadline else "")),
        "task.unassigned": ("Вас знято із завдання", f"Вас знято з виконання завдання «{t}»."),
        "task.accepted": ("Завдання прийнято", f"Завдання «{t}» прийнято: {a}."),
        "task.declined": ("Завдання відхилено", f"Завдання «{t}» відхилено: {a}." + why),
        "task.deadline_reminder": ("Нагадування про дедлайн", (
            f"До дедлайну завдання «{t}» лишилося менше двох годин ({deadline})." if step == "r2"
            else f"До дедлайну завдання «{t}» лишилося близько {human_minutes(step[2:])} ({deadline})." if (step or "").startswith("m:")
            else f"До дедлайну завдання «{t}» лишилося менше доби ({deadline}).")),
        "task.overdue": ("Завдання прострочено", (
            f"Завдання «{t}» досі не виконано, дедлайн був {deadline}." if step == "overdue_repeat"
            else f"Завдання «{t}» прострочено вже понад {human_minutes(step[2:])}, дедлайн був {deadline}." if (step or "").startswith("o:") and step != "o:0"
            else f"Завдання «{t}» прострочено, дедлайн був {deadline}.")),
        "task.subtask_done": ("Підзавдання виконано", f"Підзавдання «{t}» виконано: {a}."),
        "task.needs_help": ("Потрібна допомога", f"Потрібна допомога із завданням «{t}» ({a})." + (f" {n}" if n else "")),
        "task.submitted": ("Очікує перевірки", f"Завдання «{t}» очікує вашої перевірки ({a})."),
        "task.approved": ("Результат підтверджено", f"Результат завдання «{t}» підтверджено."),
        "task.rejected": ("Повернуто на доопрацювання", f"Завдання «{t}» повернуто на доопрацювання." + why),
        "task.cancelled": ("Завдання скасовано", f"Завдання «{t}» скасовано." + why),
        "task.reopened": ("Завдання відкрито знову", f"Завдання «{t}» відкрито знову."),
        "task.deadline_changed": ("Змінено дедлайн", f"Новий дедлайн завдання «{t}»: {deadline or 'без дедлайну'}."),
        "task.curator_assigned": ("Вас призначено куратором", f"Ви куратор завдання «{t}»."),
        "project.lead_assigned": ("Вас призначено керівником проєкту", f"Ви керівник проєкту «{t}»."),
        "task.call_requested": ("Критичне завдання прострочено", f"Критичне завдання «{t}» прострочено. Потрібна негайна реакція."),
        "meeting.created": ("Нове опитування часу", f"{a} просить позначити, коли вам зручно: «{t}»."),
        "meeting.finalized": ("Час зустрічі обрано", f"Для «{t}» обрано час: {deadline}." if deadline else f"Для «{t}» обрано час."),
# >>> dept-assignee:message
        "task.department_assigned": ("Завдання для вашого відділу",
            f"Вашому відділу доручено завдання «{t}»." + (f" Дедлайн: {deadline}." if deadline else "") + " Призначте виконавця зі свого відділу."),
# <<< dept-assignee:message
        PING: ("Перевірка зв'язку", "Тестова подія з OMS. Якщо ви це бачите, webhook налаштовано правильно."),
    }
    return msg.get(event, (EVENT_LABELS.get(event, event), t))


def build_payload(*, event_id, event: str, created_at: dt.datetime, org: dict, recipient: dict, title: str,
                  text: str, url: str, data: dict) -> dict:
    """Стабільний формат тіла webhook (version 1). Поля лише додаються, наявні не змінюють сенсу."""
    return {
        "version": PAYLOAD_VERSION,
        "id": str(event_id),
        "type": event,
        "created_at": created_at.astimezone(dt.timezone.utc).isoformat().replace("+00:00", "Z"),
        "organization": org,
        "recipient": recipient,
        "message": {"title": title, "text": text, "url": url},
        "data": data,
    }
