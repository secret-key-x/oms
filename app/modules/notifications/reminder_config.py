"""Налаштування нагадувань: правила організації й окремих завдань (робота з БД). Чиста логіка лежить у reminders.py."""
import uuid
from zoneinfo import ZoneInfo

from sqlalchemy import select

from app.core.errors import DomainError
from app.models import Organization, Task
from app.models.base import utcnow
from app.modules.audit import service as audit
from app.modules.audit.service import AuditActor
from app.modules.notifications import reminders as rem
from app.modules.permissions import policy
from app.modules.permissions.policy import Actor
from app.modules.tasks import rules as task_rules
from app.modules.tasks import service as tasks_service

RESYNC_LIMIT = 5000


async def _org_settings(session, org_id: uuid.UUID) -> dict:
    return (await session.execute(select(Organization.settings).where(Organization.id == org_id))).scalar_one_or_none() or {}


def org_form_view(settings) -> dict:
    rules, source = rem.effective_rules(None, settings)
    return {"source": source, "scope": "org", **rem.form_view(rules, "org")}


async def task_view(session, org_id: uuid.UUID, task: Task, tz: str, can_edit: bool) -> dict:
    """Дані для блоку «Нагадування» на сторінці завдання: звідки правила, розклад із позначками «надіслано», форма."""
    settings = await _org_settings(session, org_id)
    rules, source = rem.effective_rules(task.reminder_rules, settings)
    steps = rem.build_schedule(task.deadline, rules) if task.deadline else []
    zone = ZoneInfo(tz)
    schedule = [{"at": s.at.astimezone(zone).strftime("%d.%m.%Y %H:%M"), "label": rem.step_label(s),
                 "sent": i < task.reminder_step, "overdue": s.overdue} for i, s in enumerate(steps[:40])]
    return {"source": source, "scope": "task", "can_edit": can_edit and task.status not in task_rules.FINAL,
            "has_deadline": task.deadline is not None, "schedule": schedule, "total": len(steps),
            **rem.form_view(rules, "task")}


async def _resync(session, org_id: uuid.UUID, settings: dict) -> None:
    """Після зміни правил організації завдання без власних правил перераховуються: минулі кроки вважаються пройденими."""
    now = utcnow()
    plan, _ = rem.effective_rules(None, settings)
    rows = (await session.execute(select(Task).where(
        Task.organization_id == org_id, Task.reminder_rules.is_(None), Task.deadline.is_not(None),
        Task.status.not_in(task_rules.FINAL)).limit(RESYNC_LIMIT))).scalars()
    for t in rows:
        t.reminder_step = rem.past_count(rem.build_schedule(t.deadline, plan), now)
        t.next_reminder_at = None


async def set_org_rules(session, org_id: uuid.UUID, actor: Actor, rules, audit_actor: AuditActor) -> None:
    """rules: None означає стандартні, список означає власні правила організації ([] вимикає нагадування)."""
    if not actor.is_owner:
        raise DomainError("forbidden", 403)
    org = (await session.execute(select(Organization).where(Organization.id == org_id))).scalar_one()
    settings = dict(org.settings or {})
    if rules is None:
        settings.pop("reminders", None)
    else:
        settings["reminders"] = {"rules": rules}
    org.settings = settings
    audit.record(session, org_id, "organization.settings_updated", "organization", org_id, audit_actor,
                 {"reminders": "default" if rules is None else rules})
    await session.flush()
    await _resync(session, org_id, settings)


async def set_task_rules(session, org_id: uuid.UUID, actor: Actor, task_id: uuid.UUID, rules, audit_actor: AuditActor) -> Task:
    """rules: None означає «як в організації», [] означає «без нагадувань», список означає власні правила завдання."""
    task = await tasks_service._load_task(session, org_id, task_id, for_update=True)
    snap = await tasks_service._snapshot(session, org_id, task)
    tasks_service._require_view(actor, snap)
    if not policy.can_manage_task(actor, snap.access):
        raise DomainError("forbidden", 403)
    if task.status in task_rules.FINAL:
        raise DomainError("task_closed", 409)
    settings = await _org_settings(session, org_id)
    task.reminder_rules = rules
    plan, _ = rem.effective_rules(rules, settings)
    task.reminder_step = rem.past_count(rem.build_schedule(task.deadline, plan), utcnow()) if task.deadline else 0
    task.next_reminder_at = None
    task.updated_at = utcnow()
    audit.record(session, org_id, "task.reminders_changed", "task", task.id, audit_actor,
                 {"mode": "org" if rules is None else ("off" if rules == [] else "custom"), "rules": rules})
    await session.flush()
    return task
