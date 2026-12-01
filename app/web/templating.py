"""Фільтри й глобальні функції Jinja2. Без залежностей від FastAPI та БД, щоб шаблони тестувались окремо."""
from zoneinfo import ZoneInfo

from app.modules.tasks import rules

_STATUS_CLASS = {"created": "", "pending_acceptance": "warn", "in_progress": "accent", "needs_help": "bad",
                 "in_review": "warn", "done": "ok", "cancelled": ""}


def fmt_dt(value, tz: str = "Europe/Kyiv") -> str:
    return value.astimezone(ZoneInfo(tz)).strftime("%d.%m.%Y %H:%M") if value else "—"


def fmt_dt_input(value, tz: str = "Europe/Kyiv") -> str:
    return value.astimezone(ZoneInfo(tz)).strftime("%Y-%m-%dT%H:%M") if value else ""


def register(env) -> None:
    env.filters["dt"] = fmt_dt
    env.filters["dtinput"] = fmt_dt_input
    env.globals.update(
        status_label=lambda s: rules.STATUS_LABELS.get(s, s),
        priority_label=lambda p: rules.PRIORITY_LABELS.get(p, p),
        status_class=lambda s: _STATUS_CLASS.get(s, ""),
        action_label=lambda a, sub=False: "Позначити виконаним" if (a == "submit" and sub) else rules.ACTION_LABELS.get(a, a),
        priorities=rules.PRIORITIES,
    )
