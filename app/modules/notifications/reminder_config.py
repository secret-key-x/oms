"""Нагадування: плашки в завданнях і шаблони організації (робота з БД). Чиста логіка лежить у reminder_rules.py."""
import secrets
import uuid
from zoneinfo import ZoneInfo

from sqlalchemy import select

from app.core.errors import DomainError
from app.models import Organization, Task
from app.models.base import utcnow
from app.modules.audit import service as audit
from app.modules.audit.service import AuditActor
from app.modules.notifications import reminder_rules as rem
from app.modules.permissions import policy
from app.modules.permissions.policy import Actor
from app.modules.tasks import rules as task_rules
from app.modules.tasks import service as tasks_service

RESYNC_LIMIT = 5000
Row = tuple  # сім паралельних списків із форми: kind, offset, offset_unit, count, every, every_unit, to


async def _org_settings(session, org_id: uuid.UUID) -> dict:
    return (await session.execute(select(Organization.settings).where(Organization.id == org_id))).scalar_one_or_none() or {}


def _one_rule(row: Row) -> dict:
    rules = rem.rows_to_rules(*row)
    if not rules:
        raise ValueError("Вкажіть, за скільки нагадувати")
    return rules[0]


# ---------------- дані для сторінок ----------------
def _lines(rules: list[dict]) -> list[str]:
    return [rem.describe_rule(r) for r in rules]


def org_view(settings) -> dict:
    templates, default = rem.org_config(settings)
    default_label = "Без нагадувань" if default == "off" else next((t["name"] for t in templates if t["id"] == default), "Стандартні")
    return {"default": default or "", "default_label": default_label,
            "templates": [{**t, "lines": _lines(t["rules"]), "is_default": t["id"] == default} for t in templates],
            "can_add": len(templates) < rem.MAX_TEMPLATES}


async def task_view(session, org_id: uuid.UUID, task: Task, tz: str, can_edit: bool) -> dict:
    """Дані для блоку «Нагадування» на сторінці завдання (або підзавдання)."""
    settings = await _org_settings(session, org_id)
    plates, source = rem.effective_plates(task.reminder_rules, settings)
    steps = rem.build_schedule(task.deadline, rem.flatten(plates)) if task.deadline else []
    zone = ZoneInfo(tz)
    templates, _ = rem.org_config(settings)
    return {
        "source": source, "can_edit": can_edit and task.status not in task_rules.FINAL,
        "has_deadline": task.deadline is not None, "total": len(steps),
        "plates": [{"title": p["title"], "origin": p.get("origin", "custom"), "lines": _lines(p["rules"])} for p in plates],
        "schedule": [{"at": s.at.astimezone(zone).strftime("%d.%m.%Y %H:%M"), "label": rem.step_label(s),
                      "sent": i < task.reminder_step, "overdue": s.overdue} for i, s in enumerate(steps[:40])],
        "templates": [{"id": t["id"], "name": t["name"], "description": t["description"], "lines": _lines(t["rules"])} for t in templates],
    }


# ---------------- плашки завдання ----------------
async def _mutate_task(session, org_id: uuid.UUID, actor: Actor, task_id: uuid.UUID, fn, audit_actor: AuditActor, info: str) -> Task:
    """fn(плашки, налаштування організації) повертає новий список плашок або None (скинути до налаштувань організації)."""
    task = await tasks_service._load_task(session, org_id, task_id, for_update=True)
    snap = await tasks_service._snapshot(session, org_id, task)
    tasks_service._require_view(actor, snap)
    if not policy.can_manage_task(actor, snap.access):
        raise DomainError("forbidden", 403)
    if task.status in task_rules.FINAL:
        raise DomainError("task_closed", 409)
    settings = await _org_settings(session, org_id)
    current, _ = rem.effective_plates(task.reminder_rules, settings)
    new = fn([dict(p, rules=[dict(r) for r in p["rules"]]) for p in current], settings)
    new = None if new is None else rem.validate_plates(new)
    task.reminder_rules = new
    plates, _ = rem.effective_plates(new, settings)
    task.reminder_step = rem.past_count(rem.build_schedule(task.deadline, rem.flatten(plates)), utcnow()) if task.deadline else 0
    task.next_reminder_at = None
    task.updated_at = utcnow()
    audit.record(session, org_id, "task.reminders_changed", "task", task.id, audit_actor, {"note": info, "plates": new})
    await session.flush()
    return task


async def add_plate(session, org_id, actor, task_id, template_id: str, row: Row, audit_actor) -> Task:
    """Додає плашку: з шаблону Голови (template_id) або свою (поля форми)."""
    def build(plates, settings):
        if template_id:
            templates, _ = rem.org_config(settings)
            tpl = next((t for t in templates if t["id"] == template_id), None)
            if tpl is None:
                raise ValueError("Шаблон не знайдено")
            return plates + [rem.plate_from_template(tpl)]
        return plates + [{"title": "Власне нагадування", "origin": "custom", "rules": [_one_rule(row)]}]
    return await _mutate_task(session, org_id, actor, task_id, build, audit_actor, "додано")


async def delete_plate(session, org_id, actor, task_id, index: int, audit_actor) -> Task:
    def build(plates, settings):
        if not 0 <= index < len(plates):
            raise ValueError("Немає такого нагадування")
        return plates[:index] + plates[index + 1:]
    return await _mutate_task(session, org_id, actor, task_id, build, audit_actor, "видалено")


async def reset_plates(session, org_id, actor, task_id, audit_actor) -> Task:
    return await _mutate_task(session, org_id, actor, task_id, lambda plates, settings: None, audit_actor, "як в організації")


# ---------------- шаблони організації ----------------
async def _resync(session, org_id: uuid.UUID, settings: dict) -> None:
    """Завдання без власних нагадувань перераховуються: минулі кроки вважаються пройденими."""
    now = utcnow()
    plates, _ = rem.effective_plates(None, settings)
    plan = rem.flatten(plates)
    rows = (await session.execute(select(Task).where(
        Task.organization_id == org_id, Task.reminder_rules.is_(None), Task.deadline.is_not(None),
        Task.status.not_in(task_rules.FINAL)).limit(RESYNC_LIMIT))).scalars()
    for t in rows:
        t.reminder_step = rem.past_count(rem.build_schedule(t.deadline, plan), now)
        t.next_reminder_at = None


async def _edit_org(session, org_id: uuid.UUID, actor: Actor, fn, audit_actor: AuditActor, info: str) -> None:
    """fn(шаблони, id за замовчуванням) повертає (шаблони, id за замовчуванням). Лише Голова організації."""
    if not actor.is_owner:
        raise DomainError("forbidden", 403)
    org = (await session.execute(select(Organization).where(Organization.id == org_id).with_for_update())).scalar_one()
    templates, default = rem.org_config(org.settings)
    before, _ = rem.effective_plates(None, org.settings)
    templates, default = fn([dict(t, rules=[dict(r) for r in t["rules"]]) for t in templates], default)
    templates = rem.validate_templates(templates)
    if default != "off" and not any(t["id"] == default for t in templates):
        default = None
    settings = dict(org.settings or {})
    if not templates and default is None:
        settings.pop("reminders", None)
    else:
        settings["reminders"] = {"templates": templates, "default": default}
    org.settings = settings
    audit.record(session, org_id, "organization.settings_updated", "organization", org_id, audit_actor, {"reminders": info})
    await session.flush()
    after, _ = rem.effective_plates(None, settings)
    if after != before:
        await _resync(session, org_id, settings)


async def create_template(session, org_id, actor, name: str, description: str, row: Row, audit_actor) -> None:
    rule = _one_rule(row)
    await _edit_org(session, org_id, actor, lambda ts, d: (ts + [{"id": secrets.token_hex(4), "name": name, "description": description,
                                                                  "rules": [rule]}], d), audit_actor, f"шаблон «{name}» створено")


async def add_template_rule(session, org_id, actor, template_id: str, row: Row, audit_actor) -> None:
    rule = _one_rule(row)

    def build(ts, d):
        tpl = next((t for t in ts if t["id"] == template_id), None)
        if tpl is None:
            raise ValueError("Шаблон не знайдено")
        tpl["rules"].append(rule)
        return ts, d
    await _edit_org(session, org_id, actor, build, audit_actor, "правило додано до шаблону")


async def delete_template_rule(session, org_id, actor, template_id: str, index: int, audit_actor) -> None:
    def build(ts, d):
        tpl = next((t for t in ts if t["id"] == template_id), None)
        if tpl is None or not 0 <= index < len(tpl["rules"]) or len(tpl["rules"]) < 2:
            raise ValueError("Не можна видалити правило")
        tpl["rules"].pop(index)
        return ts, d
    await _edit_org(session, org_id, actor, build, audit_actor, "правило прибрано з шаблону")


async def delete_template(session, org_id, actor, template_id: str, audit_actor) -> None:
    def build(ts, d):
        if not any(t["id"] == template_id for t in ts):
            raise ValueError("Шаблон не знайдено")
        return [t for t in ts if t["id"] != template_id], d
    await _edit_org(session, org_id, actor, build, audit_actor, "шаблон видалено")


async def set_default(session, org_id, actor, template_id: str, audit_actor) -> None:
    """template_id: "" означає стандартні, "off" означає без нагадувань, інакше id шаблону."""
    def build(ts, d):
        if template_id not in ("", "off") and not any(t["id"] == template_id for t in ts):
            raise ValueError("Шаблон не знайдено")
        return ts, (template_id or None)
    await _edit_org(session, org_id, actor, build, audit_actor, "змінено нагадування за замовчуванням")
