import datetime as dt
import uuid
from dataclasses import dataclass
from zoneinfo import ZoneInfo

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import DomainError
from app.models import (
    AuditLog, Department, DepartmentMembership, Project, Task, TaskAssignment, TaskComment, User,
)
from app.models.base import utcnow
from app.modules.audit import service as audit
from app.modules.audit.service import AuditActor
from app.modules.notifications import service as notif
from app.modules.permissions import policy
from app.modules.permissions.policy import Actor, ProjectAccess, TaskAccess
from app.modules.tasks import rules

MAX_TEXT = 4000
_NOT_SET = object()


# ---------------- допоміжне ----------------
def parse_local_deadline(value: str | None, tz_name: str) -> dt.datetime | None:
    """Значення з <input type=datetime-local> читається в часовому поясі організації й зберігається в UTC."""
    value = (value or "").strip()
    if not value:
        return None
    try:
        naive = dt.datetime.fromisoformat(value)
    except ValueError:
        raise DomainError("invalid_input")
    if naive.tzinfo is None:
        naive = naive.replace(tzinfo=ZoneInfo(tz_name))
    return naive.astimezone(dt.timezone.utc)


def _clean_text(value: str | None, limit: int = MAX_TEXT) -> str | None:
    value = (value or "").strip()
    if len(value) > limit:
        raise DomainError("invalid_input")
    return value or None


async def _load_task(session: AsyncSession, org_id: uuid.UUID, task_id: uuid.UUID, for_update: bool = False) -> Task:
    stmt = select(Task).where(Task.organization_id == org_id, Task.id == task_id)
    if for_update:
        stmt = stmt.with_for_update()
    task = (await session.execute(stmt)).scalar_one_or_none()
    if task is None:
        raise DomainError("not_found", 404)
    return task


@dataclass
class Snapshot:
    task: Task
    assigns: list[TaskAssignment]
    children: list  # рядки (id, status, deadline)
    access: TaskAccess
    parent: Task | None


async def _snapshot(session: AsyncSession, org_id: uuid.UUID, task: Task) -> Snapshot:
    assigns = list((await session.execute(select(TaskAssignment).where(
        TaskAssignment.organization_id == org_id, TaskAssignment.task_id == task.id))).scalars())
    children = (await session.execute(select(Task.id, Task.status, Task.deadline, Task.delegated_department_id).where(
        Task.organization_id == org_id, Task.parent_task_id == task.id))).all()
    child_assignees: frozenset = frozenset()
    if children:
        child_assignees = frozenset((await session.execute(select(TaskAssignment.user_id).where(
            TaskAssignment.organization_id == org_id, TaskAssignment.task_id.in_([c.id for c in children]),
            TaskAssignment.status != "declined"))).scalars())
    child_delegated = frozenset(c.delegated_department_id for c in children if c.delegated_department_id)
    parent = parent_access = None
    if task.parent_task_id:
        parent = await _load_task(session, org_id, task.parent_task_id)
        p_ids = frozenset((await session.execute(select(TaskAssignment.user_id).where(
            TaskAssignment.organization_id == org_id, TaskAssignment.task_id == parent.id,
            TaskAssignment.status != "declined"))).scalars())
        parent_access = TaskAccess(parent.author_id, parent.curator_id, parent.department_id, p_ids,
                                   delegated_department_id=parent.delegated_department_id)
    access = TaskAccess(
        task.author_id, task.curator_id, task.department_id,
        frozenset(a.user_id for a in assigns if a.status != "declined"), child_assignees, parent_access,
        task.delegated_department_id, child_delegated)
    return Snapshot(task, assigns, children, access, parent)


def make_ctx(actor: Actor, task: Task, assignments: list[tuple[uuid.UUID, str]], children_total: int,
             children_open: int, access: TaskAccess) -> rules.TaskCtx:
    """Контекст дозволених дій. assignments: пари (user_id, статус виконавця)."""
    mine = next((st for uid, st in assignments if uid == actor.user_id), None)
    active = sum(1 for _, st in assignments if st in ("pending", "accepted"))
    return rules.TaskCtx(
        status=task.status, is_subtask=task.parent_task_id is not None, requires_report=task.requires_report,
        my_assignment=mine, has_assignments=active > 0, has_children=children_total > 0, open_children=children_open,
        can_manage=policy.can_manage_task(actor, access), can_confirm=policy.can_confirm_task(actor, access),
        sole_assignee=mine == "accepted" and active == 1)


def _ctx(actor: Actor, snap: Snapshot) -> rules.TaskCtx:
    return make_ctx(actor, snap.task, [(a.user_id, a.status) for a in snap.assigns], len(snap.children),
                    sum(1 for c in snap.children if c.status not in rules.FINAL), snap.access)


async def get_ctx(session: AsyncSession, org_id: uuid.UUID, actor: Actor, task_id: uuid.UUID) -> rules.TaskCtx:
    """Контекст дій для одного завдання (з перевіркою, що людина його бачить)."""
    task = await _load_task(session, org_id, task_id)
    snap = await _snapshot(session, org_id, task)
    _require_view(actor, snap)
    return _ctx(actor, snap)


async def _load_project(session: AsyncSession, org_id: uuid.UUID, project_id: uuid.UUID) -> Project:
    p = (await session.execute(select(Project).where(Project.organization_id == org_id, Project.id == project_id))).scalar_one_or_none()
    if p is None:
        raise DomainError("project_not_found", 404)
    return p


def _project_access(p: Project) -> ProjectAccess:
    return ProjectAccess(created_by=p.created_by, lead_id=p.lead_id, department_id=p.department_id)


def _require_view(actor: Actor, snap: Snapshot) -> None:
    if not policy.can_view_task(actor, snap.access):
        raise DomainError("not_found", 404)  # чуже завдання не розкриває навіть свого існування


async def _user_with_dept(session: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID):
    row = (await session.execute(
        select(User, DepartmentMembership.department_id)
        .outerjoin(DepartmentMembership, and_(DepartmentMembership.organization_id == User.organization_id,
                                              DepartmentMembership.user_id == User.id))
        .where(User.organization_id == org_id, User.id == user_id, User.is_active.is_(True)))).first()
    if row is None:
        raise DomainError("member_not_found", 404)
    return row[0], row[1]


async def _settle_task(session: AsyncSession, org_id: uuid.UUID, task: Task) -> None:
    statuses = list((await session.execute(select(TaskAssignment.status).where(
        TaskAssignment.organization_id == org_id, TaskAssignment.task_id == task.id))).scalars())
    has_children = (await session.execute(select(Task.id).where(
        Task.organization_id == org_id, Task.parent_task_id == task.id).limit(1))).first() is not None
    task.status = rules.settle(task.status, statuses, has_children)


# ---------------- створення та зміна ----------------
async def _assign(session, org_id, actor: Actor, task: Task, user_id: uuid.UUID, audit_actor: AuditActor) -> None:
    if task.status in rules.FINAL:
        raise DomainError("task_closed", 409)
    user, dept = await _user_with_dept(session, org_id, user_id)
    if not policy.can_assign_task(actor, dept):
        raise DomainError("assignee_not_allowed", 403)
    existing = (await session.execute(select(TaskAssignment).where(
        TaskAssignment.task_id == task.id, TaskAssignment.user_id == user_id))).scalar_one_or_none()
    if existing is not None and existing.status != "declined":
        raise DomainError("assignee_exists", 409)
    if existing is not None:  # повторне призначення після відхилення
        existing.status, existing.decline_reason, existing.responded_at = "pending", None, None
        existing.assigned_by = actor.user_id
    else:
        session.add(TaskAssignment(organization_id=org_id, task_id=task.id, user_id=user_id,
                                   status="pending", assigned_by=actor.user_id))
    await session.flush()
    await _settle_task(session, org_id, task)
    audit.record(session, org_id, "task.assignee_added", "task", task.id, audit_actor,
                 {"user_id": user_id, "name": f"{user.last_name} {user.first_name}", "status": task.status})
    await notif.emit_task_event(session, org_id, "task.assigned", task, recipients={user_id}, actor_id=actor.user_id)


async def create_task(
    session: AsyncSession, org_id: uuid.UUID, actor: Actor, tz: str, *, title: str, description: str | None,
    deadline: dt.datetime | None, priority: str, department_id: uuid.UUID | None, curator_id: uuid.UUID | None,
    requires_report: bool, assignee_ids: list[uuid.UUID], parent_task_id: uuid.UUID | None, audit_actor: AuditActor,
    project_id: uuid.UUID | None = None, delegate_department_id: uuid.UUID | None = None,
) -> Task:
    if not policy.can_create_task(actor):
        raise DomainError("forbidden", 403)
    title = " ".join((title or "").split())
    if not title or len(title) > 300 or priority not in rules.PRIORITIES:
        raise DomainError("invalid_input")
    description = _clean_text(description, 10_000)
    now = utcnow()
    if deadline is not None and deadline < now:
        raise DomainError("deadline_in_past")

    if parent_task_id:
        parent = await _load_task(session, org_id, parent_task_id)
        if parent.parent_task_id is not None:
            raise DomainError("subtask_depth")
        if parent.status in rules.FINAL:
            raise DomainError("task_closed", 409)
        if not policy.can_manage_task(actor, (await _snapshot(session, org_id, parent)).access):
            raise DomainError("forbidden", 403)
        if deadline and parent.deadline and deadline > parent.deadline:
            raise DomainError("subtask_deadline_after_parent")
        department_id, curator_id = parent.department_id, None  # куратором лишається куратор головного завдання
        project_id = parent.project_id  # підзавдання належить проєкту головного завдання
    elif not actor.is_owner:
        department_id = actor.department_id  # голова відділу створює завдання лише у своєму відділі
        if department_id is None:
            raise DomainError("forbidden", 403)
    if department_id is not None:
        exists = (await session.execute(select(Department.id).where(
            Department.organization_id == org_id, Department.id == department_id))).first()
        if not exists:
            raise DomainError("department_not_found", 404)
    if curator_id:
        _, curator_dept = await _user_with_dept(session, org_id, curator_id)
        if not policy.can_set_curator(actor, curator_dept):
            raise DomainError("curator_not_allowed", 403)
    if project_id and not parent_task_id:
        proj = await _load_project(session, org_id, project_id)
        if proj.status != "active":
            raise DomainError("project_not_active", 409)
        if not policy.can_manage_project(actor, _project_access(proj)):
            raise DomainError("forbidden", 403)
        if curator_id is None:
            curator_id = proj.lead_id  # керівник проєкту відповідає за результат його завдань, якщо куратора не вказано

    task = Task(organization_id=org_id, parent_task_id=parent_task_id, project_id=project_id, title=title,
                description=description, status="created", priority=priority, deadline=deadline, author_id=actor.user_id,
                curator_id=curator_id, department_id=department_id, requires_report=requires_report)
    session.add(task)
    await session.flush()
    audit.record(session, org_id, "task.created", "task", task.id, audit_actor,
                 {"title": title, "parent_task_id": parent_task_id, "priority": priority, "deadline": deadline})
    for uid in dict.fromkeys(assignee_ids):
        await _assign(session, org_id, actor, task, uid, audit_actor)
    if delegate_department_id:  # у списку виконавців обрано відділ: голова відділу отримає сповіщення
        await delegate_task(session, org_id, actor, task, delegate_department_id, audit_actor)
    return task


async def update_task(
    session: AsyncSession, org_id: uuid.UUID, actor: Actor, task_id: uuid.UUID, fields: dict, audit_actor: AuditActor,
) -> Task:
    """fields: будь-яка підмножина title, description, deadline, priority, curator_id, requires_report."""
    task = await _load_task(session, org_id, task_id, for_update=True)
    snap = await _snapshot(session, org_id, task)
    _require_view(actor, snap)
    if not policy.can_manage_task(actor, snap.access):
        raise DomainError("forbidden", 403)
    if task.status in rules.FINAL:
        raise DomainError("task_closed", 409)
    changes: dict = {}

    def put(name, new):
        old = getattr(task, name)
        if old != new:
            changes[name] = (old, new)
            setattr(task, name, new)

    if "title" in fields:
        title = " ".join((fields["title"] or "").split())
        if not title or len(title) > 300:
            raise DomainError("invalid_input")
        put("title", title)
    if "description" in fields:
        put("description", _clean_text(fields["description"], 10_000))
    if "priority" in fields:
        if fields["priority"] not in rules.PRIORITIES:
            raise DomainError("invalid_input")
        put("priority", fields["priority"])
    if "requires_report" in fields:
        put("requires_report", bool(fields["requires_report"]))
    if "deadline" in fields:
        new = fields["deadline"]
        if new is not None and new != task.deadline and new < utcnow():
            raise DomainError("deadline_in_past")
        if new is not None and snap.parent is not None and snap.parent.deadline and new > snap.parent.deadline:
            raise DomainError("subtask_deadline_after_parent")
        if new is not None and any(c.deadline and c.deadline > new for c in snap.children if c.status not in rules.FINAL):
            raise DomainError("parent_deadline_before_subtask")
        put("deadline", new)
    if "curator_id" in fields and task.parent_task_id is None:
        cid = fields["curator_id"]
        if cid is not None:
            _, cdept = await _user_with_dept(session, org_id, cid)
            if not policy.can_set_curator(actor, cdept):
                raise DomainError("curator_not_allowed", 403)
        put("curator_id", cid)
    if changes:
        task.updated_at = utcnow()
        audit.record(session, org_id, "task.updated", "task", task.id, audit_actor, changes)
        await session.flush()
        if "deadline" in changes:
            task.reminder_step = 0  # новий дедлайн: нагадування починаються спочатку
            task.next_reminder_at = None
            people = await notif.task_people(session, org_id, task)
            await notif.emit_task_event(session, org_id, "task.deadline_changed", task,
                                        recipients=people.assignees | {people.confirmer}, actor_id=actor.user_id)
        if "curator_id" in changes and task.curator_id:
            await notif.emit_task_event(session, org_id, "task.curator_assigned", task,
                                        recipients={task.curator_id}, actor_id=actor.user_id)
    await session.flush()
    return task


async def set_task_project(session: AsyncSession, org_id: uuid.UUID, actor: Actor, task_id: uuid.UUID,
                           project_id: uuid.UUID | None, audit_actor: AuditActor) -> Task:
    """Переносить головне завдання (разом з підзавданнями) в проєкт або виймає з нього."""
    task = await _load_task(session, org_id, task_id, for_update=True)
    snap = await _snapshot(session, org_id, task)
    _require_view(actor, snap)
    if not policy.can_manage_task(actor, snap.access):
        raise DomainError("forbidden", 403)
    if task.parent_task_id is not None:
        raise DomainError("invalid_input", 400, "Підзавдання належить проєкту головного завдання")
    old = task.project_id
    if project_id == old:
        return task
    if project_id is not None:
        proj = await _load_project(session, org_id, project_id)
        if proj.status != "active":
            raise DomainError("project_not_active", 409)
        if not policy.can_manage_project(actor, _project_access(proj)):
            raise DomainError("forbidden", 403)
    task.project_id, task.updated_at = project_id, utcnow()
    await session.execute(update(Task).where(Task.organization_id == org_id, Task.parent_task_id == task.id).values(project_id=project_id))
    audit.record(session, org_id, "task.project_changed", "task", task.id, audit_actor, {"from": old, "to": project_id})
    await session.flush()
    return task


# >>> dept-assignee:funcs
async def delegate_task(session: AsyncSession, org_id: uuid.UUID, actor: Actor, task: Task, department_id: uuid.UUID,
                        audit_actor: AuditActor) -> bool:
    """Робить відділ відповідальним за завдання або підзавдання: голова відділу отримує сповіщення й сам призначає людину."""
    if not policy.can_delegate_task(actor):
        raise DomainError("forbidden", 403)
    if task.status in rules.FINAL:
        raise DomainError("task_closed", 409)
    if not (await session.execute(select(Department.id).where(
            Department.organization_id == org_id, Department.id == department_id))).first():
        raise DomainError("department_not_found", 404)
    if task.delegated_department_id == department_id:
        return False
    head = (await session.execute(select(DepartmentMembership.user_id).where(
        DepartmentMembership.organization_id == org_id, DepartmentMembership.department_id == department_id,
        DepartmentMembership.is_head.is_(True)))).scalar_one_or_none()
    if head is None:
        raise DomainError("department_no_head", 409)  # інакше завдання нікому не дійде
    old = task.delegated_department_id
    task.delegated_department_id, task.updated_at = department_id, utcnow()
    audit.record(session, org_id, "task.delegated", "task", task.id, audit_actor, {"from": old, "to": department_id})
    await session.flush()
    await notif.emit_task_event(session, org_id, "task.department_assigned", task, recipients={head}, actor_id=actor.user_id)
    return True


async def delegate_to_department(session: AsyncSession, org_id: uuid.UUID, actor: Actor, task_id: uuid.UUID,
                                 department_id: uuid.UUID, audit_actor: AuditActor) -> Task:
    """Відділ обрано в списку виконавців наявного завдання (або підзавдання)."""
    task = await _load_task(session, org_id, task_id, for_update=True)
    snap = await _snapshot(session, org_id, task)
    _require_view(actor, snap)
    await delegate_task(session, org_id, actor, task, department_id, audit_actor)
    return task


async def clear_delegation(session: AsyncSession, org_id: uuid.UUID, actor: Actor, task_id: uuid.UUID,
                           audit_actor: AuditActor) -> Task:
    if not policy.can_delegate_task(actor):
        raise DomainError("forbidden", 403)
    task = await _load_task(session, org_id, task_id, for_update=True)
    snap = await _snapshot(session, org_id, task)
    _require_view(actor, snap)
    if task.delegated_department_id is not None:
        old, task.delegated_department_id, task.updated_at = task.delegated_department_id, None, utcnow()
        audit.record(session, org_id, "task.delegation_removed", "task", task.id, audit_actor, {"from": old})
        await session.flush()
    return task


async def _delegation_info(session: AsyncSession, org_id: uuid.UUID, task: Task, snap: Snapshot) -> dict | None:
    if task.delegated_department_id is None:
        return None
    name = (await session.execute(select(Department.name).where(
        Department.organization_id == org_id, Department.id == task.delegated_department_id))).scalar_one_or_none()
    return {"id": task.delegated_department_id, "name": name or "—", "pending": not snap.access.assignee_ids}


# <<< dept-assignee:funcs
async def add_assignee(session, org_id, actor: Actor, task_id, user_id, audit_actor) -> None:
    task = await _load_task(session, org_id, task_id, for_update=True)
    snap = await _snapshot(session, org_id, task)
    _require_view(actor, snap)
    if not policy.can_manage_task(actor, snap.access):
        raise DomainError("forbidden", 403)
    await _assign(session, org_id, actor, task, user_id, audit_actor)


async def remove_assignee(session, org_id, actor: Actor, task_id, user_id, audit_actor) -> None:
    task = await _load_task(session, org_id, task_id, for_update=True)
    snap = await _snapshot(session, org_id, task)
    _require_view(actor, snap)
    if not policy.can_manage_task(actor, snap.access):
        raise DomainError("forbidden", 403)
    a = next((x for x in snap.assigns if x.user_id == user_id), None)
    if a is None:
        raise DomainError("not_found", 404)
    if task.status in rules.FINAL or task.status == "in_review":
        raise DomainError("action_not_allowed", 409)
    await session.delete(a)
    await session.flush()
    await _settle_task(session, org_id, task)
    audit.record(session, org_id, "task.assignee_removed", "task", task.id, audit_actor,
                 {"user_id": user_id, "status": task.status})
    await notif.emit_task_event(session, org_id, "task.unassigned", task, recipients={user_id}, actor_id=actor.user_id)


# ---------------- дії над статусом ----------------
_COMMENT_KIND = {"need_help": "problem", "submit": "report", "reject": "decision", "cancel": "decision", "resume": "comment"}


async def apply_action(
    session: AsyncSession, org_id: uuid.UUID, actor: Actor, task_id: uuid.UUID, action: str,
    note: str | None, audit_actor: AuditActor,
) -> Task:
    task = await _load_task(session, org_id, task_id, for_update=True)  # блокування рядка проти паралельних змін
    snap = await _snapshot(session, org_id, task)
    _require_view(actor, snap)
    note = _clean_text(note)
    ctx = _ctx(actor, snap)
    err = rules.check_action(ctx, action, note)
    if err:
        raise DomainError(err, 400 if err in ("reason_required", "report_required", "subtasks_not_done") else 409)
    if action == "reopen" and snap.parent is not None and snap.parent.status in rules.FINAL:
        raise DomainError("task_closed", 409)

    now, old = utcnow(), task.status
    mine = next((a for a in snap.assigns if a.user_id == actor.user_id), None)
    if action == "accept":
        mine.status, mine.responded_at = "accepted", now
        new = rules.next_status(ctx, action)
    elif action == "decline":
        mine.status, mine.decline_reason, mine.responded_at = "declined", note, now
        new = rules.settle(task.status, [a.status for a in snap.assigns], ctx.has_children)
    else:
        new = rules.next_status(ctx, action)

    if action in _COMMENT_KIND and note:
        session.add(TaskComment(organization_id=org_id, task_id=task.id, author_id=actor.user_id,
                                kind=_COMMENT_KIND[action], body=note))
    if action == "cancel":  # скасування головного завдання скасовує й відкриті підзавдання
        for c in snap.children:
            if c.status not in rules.FINAL:
                child = await _load_task(session, org_id, c.id, for_update=True)
                child.status, child.updated_at = "cancelled", now
                audit.record(session, org_id, "task.cancel", "task", child.id, audit_actor,
                             {"from": c.status, "to": "cancelled", "via_parent": True})
                await session.flush()
                child_people = await notif.task_people(session, org_id, child)
                await notif.emit_task_event(session, org_id, "task.cancelled", child, recipients=child_people.assignees,
                                            actor_id=actor.user_id, note=note)
    task.status, task.updated_at = new, now
    task.completed_at = now if new == "done" else (None if action == "reopen" else task.completed_at)
    audit.record(session, org_id, f"task.{action}", "task", task.id, audit_actor,
                 {"from": old, "to": new, "note": note})
    await session.flush()
    await _notify_action(session, org_id, task, action, actor.user_id, note)
    return task


async def _notify_action(session, org_id, task: Task, action: str, actor_id, note: str | None) -> None:
    people = await notif.task_people(session, org_id, task)
    managers = people.managers | {people.confirmer}
    event, recipients = None, set()
    if action in ("accept", "decline", "need_help"):
        event, recipients = {"accept": "task.accepted", "decline": "task.declined", "need_help": "task.needs_help"}[action], managers
    elif action == "submit":
        if task.parent_task_id:
            event, recipients = "task.subtask_done", {people.confirmer}
        elif task.status == "in_review":
            event, recipients = "task.submitted", {people.confirmer}
    elif action in ("approve", "reject", "cancel", "reopen"):
        event = {"approve": "task.approved", "reject": "task.rejected", "cancel": "task.cancelled", "reopen": "task.reopened"}[action]
        recipients = people.assignees
    if event:
        await notif.emit_task_event(session, org_id, event, task, recipients=recipients, actor_id=actor_id, note=note)


async def add_comment(session, org_id, actor: Actor, task_id, body: str) -> None:
    task = await _load_task(session, org_id, task_id)
    _require_view(actor, await _snapshot(session, org_id, task))
    body = _clean_text(body)
    if not body:
        raise DomainError("invalid_input")
    session.add(TaskComment(organization_id=org_id, task_id=task.id, author_id=actor.user_id, kind="comment", body=body))
    await session.flush()


# ---------------- вибірки ----------------
def _apply_scope(stmt, org_id: uuid.UUID, actor: Actor, scope: str):
    """mine: призначені мені (разом з підзавданнями). managed: головні завдання, якими я керую."""
    if scope == "mine":
        mine = select(TaskAssignment.task_id).where(
            TaskAssignment.organization_id == org_id, TaskAssignment.user_id == actor.user_id,
            TaskAssignment.status != "declined")
        return stmt.where(Task.id.in_(mine))
    if scope == "managed":
        head = actor.is_dept_head and actor.department_id is not None and not actor.is_owner
        # голова відділу бачить у «Під моїм керівництвом» і підзавдання, доручені його відділу
        stmt = stmt.where(or_(Task.parent_task_id.is_(None), Task.delegated_department_id == actor.department_id)
                          if head else Task.parent_task_id.is_(None))
        if not actor.is_owner:
            conds = [Task.author_id == actor.user_id, Task.curator_id == actor.user_id]
            if actor.is_dept_head and actor.department_id:
                conds.append(Task.department_id == actor.department_id)
                conds.append(Task.delegated_department_id == actor.department_id)
            stmt = stmt.where(or_(*conds))
        return stmt
    raise DomainError("invalid_input")


async def calendar_tasks(session: AsyncSession, org_id: uuid.UUID, actor: Actor, scope: str,
                         start: dt.datetime, end: dt.datetime) -> list[dict]:
    stmt = _apply_scope(select(Task).where(
        Task.organization_id == org_id, Task.deadline >= start, Task.deadline < end,
        Task.status != "cancelled"), org_id, actor, scope)
    tasks = list((await session.execute(stmt.order_by(Task.deadline).limit(500))).scalars())
    return await decorate(session, org_id, tasks, utcnow())

async def list_tasks(
    session: AsyncSession, org_id: uuid.UUID, actor: Actor, *, scope: str, status: str, q: str = "",
    limit: int = 25, offset: int = 0,
) -> tuple[list[dict], int]:
    stmt = _apply_scope(select(Task).where(Task.organization_id == org_id), org_id, actor, scope)
    now = utcnow()
    if status == "open":
        stmt = stmt.where(Task.status.not_in(rules.FINAL))
    elif status == "closed":
        stmt = stmt.where(Task.status.in_(rules.FINAL))
    elif status == "overdue":
        stmt = stmt.where(Task.deadline < now, Task.status.not_in(rules.FINAL))
    for term in q.split()[:5]:
        stmt = stmt.where(func.lower(Task.title).like("%" + term.lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%", escape="\\"))
    ids = stmt.with_only_columns(Task.id).order_by(None).subquery()
    total = (await session.execute(select(func.count()).select_from(ids))).scalar_one()
    tasks = list((await session.execute(
        stmt.order_by(Task.deadline.asc().nulls_last(), Task.created_at.desc()).limit(limit).offset(offset))).scalars())
    return await decorate(session, org_id, tasks, now), total


async def decorate(session, org_id, tasks: list[Task], now: dt.datetime) -> list[dict]:
    if not tasks:
        return []
    ids = [t.id for t in tasks]
    assignees: dict = {}
    rows = (await session.execute(
        select(TaskAssignment.task_id, TaskAssignment.status, User.first_name, User.last_name)
        .join(User, and_(User.organization_id == TaskAssignment.organization_id, User.id == TaskAssignment.user_id))
        .where(TaskAssignment.organization_id == org_id, TaskAssignment.task_id.in_(ids)))).all()
    for tid, st, fn, ln in rows:
        assignees.setdefault(tid, []).append({"name": f"{ln} {fn}", "status": st})
    prog = {r[0]: (r[2], r[1]) for r in (await session.execute(
        select(Task.parent_task_id, func.count(), func.count().filter(Task.status == "done"))
        .where(Task.organization_id == org_id, Task.parent_task_id.in_(ids), Task.status != "cancelled")
        .group_by(Task.parent_task_id))).all()}
    parent_ids = {t.parent_task_id for t in tasks if t.parent_task_id}
    parents = {}
    if parent_ids:
        parents = {r.id: r.title for r in (await session.execute(
            select(Task.id, Task.title).where(Task.organization_id == org_id, Task.id.in_(parent_ids)))).all()}
    return [{
        "task": t, "assignees": assignees.get(t.id, []), "progress": prog.get(t.id),
        "parent_title": parents.get(t.parent_task_id), "overdue": rules.is_overdue(t.status, t.deadline, now),
    } for t in tasks]


_ACTION_TEXT = {
    "task.created": "створено завдання", "task.accept": "прийнято", "task.decline": "відхилено",
    "task.start": "розпочато", "task.need_help": "потрібна допомога", "task.resume": "продовжено роботу",
    "task.submit": "здано на перевірку", "task.approve": "результат підтверджено",
    "task.reject": "повернуто на доопрацювання", "task.cancel": "скасовано", "task.reopen": "відкрито знову",
    "task.attachment_added": "додано файл", "task.attachment_removed": "видалено файл",
# >>> reminders-flex:history
    "task.reminders_changed": "змінено нагадування",
# <<< reminders-flex:history
# >>> dept-assignee:history
    "task.delegated": "відділ призначено відповідальним",
    "task.delegation_removed": "відділ знято",
# <<< dept-assignee:history
}
_FIELD_TEXT = {"title": "назву", "description": "опис", "priority": "пріоритет", "deadline": "дедлайн",
               "curator_id": "куратора", "requires_report": "вимогу звіту"}


def _history_text(action: str, diff: dict) -> str:
    if action == "task.updated":
        return "змінено: " + ", ".join(_FIELD_TEXT.get(k, k) for k in diff)
    if action == "task.assignee_added":
        return f"призначено виконавця: {diff.get('name', '')}"
    if action == "task.assignee_removed":
        return "знято виконавця"
    if action in _ACTION_TEXT:
        text = _ACTION_TEXT[action]
        if diff.get("from") and diff.get("to") and diff["from"] != diff["to"]:
            text += f" ({rules.STATUS_LABELS.get(diff['from'])} → {rules.STATUS_LABELS.get(diff['to'])})"
        return text + (f". {diff['note']}" if diff.get("note") else "")
    return action


async def get_detail(session: AsyncSession, org_id: uuid.UUID, actor: Actor, task_id: uuid.UUID) -> dict:
    task = await _load_task(session, org_id, task_id)
    snap = await _snapshot(session, org_id, task)
    _require_view(actor, snap)
    ctx = _ctx(actor, snap)
    comments = list((await session.execute(select(TaskComment).where(
        TaskComment.organization_id == org_id, TaskComment.task_id == task.id)
        .order_by(TaskComment.created_at))).scalars())
    history_rows = list((await session.execute(select(AuditLog).where(
        AuditLog.organization_id == org_id, AuditLog.entity_type == "task", AuditLog.entity_id == task.id)
        .order_by(AuditLog.id.desc()).limit(100))).scalars())
    child_tasks = list((await session.execute(select(Task).where(
        Task.organization_id == org_id, Task.parent_task_id == task.id)
        .order_by(Task.deadline.asc().nulls_last(), Task.created_at))).scalars())
    wanted = {task.author_id, task.curator_id, *[a.user_id for a in snap.assigns],
              *[c.author_id for c in comments], *[h.actor_user_id for h in history_rows]} - {None}
    names = {u.id: f"{u.last_name} {u.first_name}" for u in (await session.execute(
        select(User).where(User.organization_id == org_id, User.id.in_(wanted)))).scalars()}
    dept = None
    if task.department_id:
        dept = (await session.execute(select(Department.name).where(
            Department.organization_id == org_id, Department.id == task.department_id))).scalar_one_or_none()
    project = None
    if task.project_id:
        row = (await session.execute(select(Project.id, Project.name, Project.color).where(
            Project.organization_id == org_id, Project.id == task.project_id))).first()
        project = {"id": row[0], "name": row[1], "color": row[2]} if row else None
    now = utcnow()
    return {
        "task": task, "ctx": ctx, "actions": rules.available_actions(ctx), "department_name": dept, "project": project,
        "parent": snap.parent, "delegation": await _delegation_info(session, org_id, task, snap),
        "overdue": rules.is_overdue(task.status, task.deadline, now),
        "author": names.get(task.author_id), "curator": names.get(task.curator_id),
        "assignees": [{"user_id": a.user_id, "name": names.get(a.user_id, "—"), "status": a.status,
                       "reason": a.decline_reason} for a in snap.assigns],
        "children": await decorate(session, org_id, child_tasks, now),
        "comments": [{"who": names.get(c.author_id, "—"), "kind": c.kind, "body": c.body, "at": c.created_at} for c in comments],
        "history": [{"who": names.get(h.actor_user_id, "система"), "text": _history_text(h.action, h.diff or {}),
                     "at": h.created_at} for h in history_rows],
        "can_manage": ctx.can_manage, "can_create_sub": policy.can_create_task(actor) and ctx.can_manage
                      and task.parent_task_id is None and task.status not in rules.FINAL,
    }


async def assignable_users(session: AsyncSession, org_id: uuid.UUID, actor: Actor) -> list[dict]:
    """Кого можна призначати: Голова організації будь-кого, голова відділу лише свій відділ."""
    stmt = (select(User.id, User.first_name, User.last_name, Department.name)
            .outerjoin(DepartmentMembership, and_(DepartmentMembership.organization_id == User.organization_id,
                                                  DepartmentMembership.user_id == User.id))
            .outerjoin(Department, and_(Department.organization_id == DepartmentMembership.organization_id,
                                        Department.id == DepartmentMembership.department_id))
            .where(User.organization_id == org_id, User.is_active.is_(True))
            .order_by(User.last_name, User.first_name).limit(500))
    if not actor.is_owner:
        if not actor.is_dept_head or actor.department_id is None:
            return []
        stmt = stmt.where(DepartmentMembership.department_id == actor.department_id)
    return [{"id": r[0], "name": f"{r[2]} {r[1]}", "department": r[3]} for r in (await session.execute(stmt)).all()]


async def my_counts(session: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID) -> tuple[int, int]:
    """(відкриті завдання, з них прострочені) для поточної людини."""
    mine = select(TaskAssignment.task_id).where(
        TaskAssignment.organization_id == org_id, TaskAssignment.user_id == user_id, TaskAssignment.status != "declined")
    base = select(func.count()).select_from(Task).where(
        Task.organization_id == org_id, Task.id.in_(mine), Task.status.not_in(rules.FINAL))
    open_n = (await session.execute(base)).scalar_one()
    late_n = (await session.execute(base.where(Task.deadline < utcnow()))).scalar_one()
    return open_n, late_n


async def release_user(session: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID, audit_actor: AuditActor) -> None:
    """Деактивація людини: її відкриті призначення відхиляються, куратором вона більше не числиться."""
    rows = (await session.execute(
        select(TaskAssignment, Task)
        .join(Task, and_(Task.organization_id == TaskAssignment.organization_id, Task.id == TaskAssignment.task_id))
        .where(TaskAssignment.organization_id == org_id, TaskAssignment.user_id == user_id,
               TaskAssignment.status.in_(("pending", "accepted")), Task.status.not_in(rules.FINAL)))).all()
    now = utcnow()
    for a, task in rows:
        a.status, a.decline_reason, a.responded_at = "declined", "Учасника деактивовано", now
        await session.flush()
        await _settle_task(session, org_id, task)
        audit.record(session, org_id, "task.decline", "task", task.id, audit_actor,
                     {"from": None, "to": task.status, "note": "Учасника деактивовано"})
        people = await notif.task_people(session, org_id, task)
        await notif.emit_task_event(session, org_id, "task.declined", task, recipients=people.managers | {people.confirmer},
                                    actor_id=None, note="Учасника деактивовано")
    led = (await session.execute(select(Project).where(
        Project.organization_id == org_id, Project.lead_id == user_id, Project.status != "archived"))).scalars().all()
    for project in led:  # проєкт лишається без керівника, поки Голова не призначить нового
        project.lead_id = None
        audit.record(session, org_id, "project.lead_changed", "project", project.id, audit_actor, {"lead_id": (user_id, None)})
    curated = (await session.execute(select(Task).where(
        Task.organization_id == org_id, Task.curator_id == user_id, Task.status.not_in(rules.FINAL)))).scalars().all()
    for task in curated:
        task.curator_id = None
        audit.record(session, org_id, "task.updated", "task", task.id, audit_actor, {"curator_id": (user_id, None)})
    await session.flush()
