"""Чисті правила завдань: статуси, дозволені дії та переходи. Без доступу до БД, повністю тестуються окремо."""
import datetime as dt
from dataclasses import dataclass

STATUSES = ("created", "pending_acceptance", "in_progress", "needs_help", "in_review", "done", "cancelled")
FINAL = frozenset({"done", "cancelled"})
PRIORITIES = ("low", "normal", "high", "critical")
ACTIONS = ("accept", "decline", "start", "need_help", "resume", "submit", "approve", "reject", "cancel", "reopen")
NOTE_REQUIRED = frozenset({"decline", "need_help", "reject"})  # submit: лише якщо requires_report

STATUS_LABELS = {
    "created": "Створено", "pending_acceptance": "Очікує прийняття", "in_progress": "У роботі",
    "needs_help": "Потребує допомоги", "in_review": "Очікує перевірки", "done": "Виконано",
    "cancelled": "Скасовано",
}
PRIORITY_LABELS = {"low": "Низький", "normal": "Звичайний", "high": "Високий", "critical": "Критичний"}
ACTION_LABELS = {
    "accept": "Прийняти", "decline": "Відхилити", "start": "Розпочати", "need_help": "Потрібна допомога",
    "resume": "Продовжую роботу", "submit": "Здати на перевірку", "approve": "Підтвердити результат",
    "reject": "Повернути на доопрацювання", "cancel": "Скасувати", "reopen": "Відкрити знову",
}


@dataclass(frozen=True)
class TaskCtx:
    status: str
    is_subtask: bool
    requires_report: bool
    my_assignment: str | None  # None | pending | accepted | declined
    has_assignments: bool
    has_children: bool
    open_children: int  # підзавдання, які ще не виконані й не скасовані
    can_manage: bool
    can_confirm: bool
    sole_assignee: bool = False  # я єдиний активний виконавець


def check_action(ctx: TaskCtx, action: str, note: str | None) -> str | None:
    """Повертає код помилки з i18n.ERRORS або None, якщо дія дозволена."""
    s = ctx.status
    note = (note or "").strip()
    mine = ctx.my_assignment
    if action not in ACTIONS:
        return "action_not_allowed"
    if action in ("accept", "decline"):
        if s in FINAL or mine != "pending":
            return "action_not_allowed"
        return "reason_required" if action == "decline" and not note else None
    if action == "start":
        ok = ctx.can_manage and s == "created" and not ctx.has_assignments
        return None if ok else "action_not_allowed"
    if action in ("need_help", "resume"):
        wanted = "in_progress" if action == "need_help" else "needs_help"
        if s != wanted or not (mine == "accepted" or ctx.can_manage):
            return "action_not_allowed"
        return "reason_required" if action == "need_help" and not note else None
    if action == "submit":
        if s not in ("in_progress", "needs_help") or mine != "accepted":
            return "action_not_allowed"
        if ctx.open_children:
            return "subtasks_not_done"
        return "report_required" if ctx.requires_report and not note else None
    if action == "approve":
        if ctx.is_subtask or not ctx.can_confirm:
            return "action_not_allowed"
        ready = s == "in_review" or (s == "in_progress" and not ctx.has_assignments)
        if not ready:
            return "action_not_allowed"
        return "subtasks_not_done" if ctx.open_children else None
    if action == "reject":
        if ctx.is_subtask or not ctx.can_confirm or s != "in_review":
            return "action_not_allowed"
        return None if note else "reason_required"
    if action == "cancel":
        return None if ctx.can_manage and s not in FINAL else "action_not_allowed"
    if action == "reopen":
        allowed = ctx.can_manage if ctx.is_subtask else ctx.can_confirm
        return None if allowed and s in FINAL else "action_not_allowed"
    return "action_not_allowed"


def next_status(ctx: TaskCtx, action: str) -> str:
    s = ctx.status
    if action == "accept":
        return "in_progress" if s in ("created", "pending_acceptance") else s
    if action == "start" or action == "resume" or action == "reject":
        return "in_progress"
    if action == "need_help":
        return "needs_help"
    if action == "submit":
        # підзавдання не проходять перевірку; те саме, якщо єдиний виконавець сам підтверджує результат
        if ctx.is_subtask or (ctx.sole_assignee and ctx.can_confirm):
            return "done"
        return "in_review"
    if action == "approve":
        return "done"
    if action == "cancel":
        return "cancelled"
    if action == "reopen":
        return "in_progress" if s == "done" else "created"
    return s  # decline змінює статус залежно від решти виконавців (див. settle)


def available_actions(ctx: TaskCtx) -> list[str]:
    # note="x": кнопка показується, а обов'язкове пояснення збирається у формі
    return [a for a in ACTIONS if check_action(ctx, a, "x") is None]


def settle(status: str, assignment_statuses: list[str], has_children: bool) -> str:
    """Статус після зміни складу виконавців (відхилення, додавання, видалення)."""
    if status in FINAL or status == "in_review":
        return status
    accepted = "accepted" in assignment_statuses
    pending = "pending" in assignment_statuses
    if status in ("created", "pending_acceptance"):
        if accepted:
            return "in_progress"
        return "pending_acceptance" if pending else "created"
    if status in ("in_progress", "needs_help") and not accepted and not has_children:
        return "pending_acceptance" if pending else "created"
    return status


def is_overdue(status: str, deadline: dt.datetime | None, now: dt.datetime | None = None) -> bool:
    if deadline is None or status in FINAL:
        return False
    return deadline < (now or dt.datetime.now(dt.timezone.utc))
