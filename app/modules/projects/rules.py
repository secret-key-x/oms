"""Чисті правила проєктів: стовпці дошки, дозволені переміщення карток, стан проєкту, шаблони. Без БД."""
import datetime as dt
from zoneinfo import ZoneInfo

from app.modules.tasks import rules as task_rules

COLORS = {"violet": "Фіолетовий", "blue": "Синій", "teal": "Бірюзовий", "green": "Зелений",
          "orange": "Помаранчевий", "red": "Червоний", "pink": "Рожевий", "gray": "Сірий"}
DEFAULT_COLOR = "violet"
STATUSES = ("active", "completed", "archived")
STATUS_LABELS = {"active": "Активний", "completed": "Завершений", "archived": "В архіві"}
BOARD_COLUMNS = ("created", "pending_acceptance", "in_progress", "needs_help", "in_review", "done")
PRIORITY_RANK = {"critical": 0, "high": 1, "normal": 2, "low": 3}
HEALTH_LABELS = {"ok": "У графіку", "risk": "Є ризики", "late": "Прострочено", "done": "Завершено", "archived": "В архіві"}
HEALTH_CLASS = {"ok": "ok", "risk": "warn", "late": "bad", "done": "ok", "archived": ""}

# порядок = пріоритет, коли до одного стовпця веде кілька дій
MOVE_ACTIONS = ("start", "accept", "resume", "need_help", "submit", "approve", "reject", "cancel", "reopen")

# Шаблон «Організація заходу»: (заголовок, за скільки днів до дедлайну проєкту; мінус = після)
EVENT_TEMPLATE = (
    ("Узгодити дату й формат", 21), ("Забронювати приміщення", 18), ("Підготувати анонс", 14),
    ("Підготувати техніку", 5), ("Провести захід", 0), ("Підсумки та подяки", -3),
)
TEMPLATES = {"empty": ("Порожній проєкт", ()), "event": ("Організація заходу", EVENT_TEMPLATE)}


def note_mode(ctx: task_rules.TaskCtx, action: str) -> str:
    """required, optional або none: чи потрібне пояснення для цієї дії."""
    if action in task_rules.NOTE_REQUIRED or (action == "submit" and ctx.requires_report):
        return "required"
    return "optional" if action in ("cancel", "resume") else "none"


def moves_for(ctx: task_rules.TaskCtx) -> dict[str, dict]:
    """Куди цю людину можна перемістити картку: {статус: {action, note}}. Це лише підказка інтерфейсу,
    справжню перевірку виконує tasks.service.apply_action у момент переміщення."""
    out: dict[str, dict] = {}
    for action in MOVE_ACTIONS:
        if task_rules.check_action(ctx, action, "x") is not None:  # "x": обов'язкове пояснення збирається окремо
            continue
        target = task_rules.next_status(ctx, action)
        if target != ctx.status and target not in out:
            out[target] = {"action": action, "note": note_mode(ctx, action)}
    return out


def health(*, status: str, total: int, done: int, open_: int, overdue: int, help_: int,
           deadline: dt.date | None, today: dt.date) -> str:
    if status == "completed":
        return "done"
    if status == "archived":
        return "archived"
    if deadline and deadline < today and open_ > 0:
        return "late"
    if overdue > 0 or help_ > 0:
        return "risk"
    if deadline and 0 <= (deadline - today).days <= 3 and open_ > 0 and total > 0 and done * 100 / total < 80:
        return "risk"  # дедлайн близько, а готово менше 80%
    return "ok"


def template_deadline(project_deadline: dt.date | None, days_before: int, tz: str, now: dt.datetime) -> dt.datetime | None:
    """Дедлайн завдання шаблону (18:00 за часом організації). Минулі дати не призначаємо."""
    if project_deadline is None:
        return None
    day = project_deadline - dt.timedelta(days=days_before)
    value = dt.datetime(day.year, day.month, day.day, 18, 0, tzinfo=ZoneInfo(tz)).astimezone(dt.timezone.utc)
    return value if value > now else None
