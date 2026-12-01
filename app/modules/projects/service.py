import datetime as dt
import json
import uuid
from zoneinfo import ZoneInfo

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.core.errors import DomainError
from app.models import Department, DepartmentMembership, Project, Task, TaskAssignment, User
from app.models.base import utcnow
from app.modules.audit import service as audit
from app.modules.audit.service import AuditActor
from app.modules.notifications import events
from app.modules.notifications import service as notif
from app.modules.permissions import policy
from app.modules.permissions.policy import Actor, ProjectAccess, TaskAccess
from app.modules.projects import rules as pr
from app.modules.tasks import rules as task_rules
from app.modules.tasks import service as tasks_service

BOARD_LIMIT = 500


# ---------------- доступ ----------------
def visible_task_cond(actor: Actor):
    """Які головні завдання проєкту бачить людина без прав керування проєктом: де вона автор, куратор або виконавець
    (у т. ч. виконавець підзавдання)."""
    mine = select(TaskAssignment.task_id).where(
        TaskAssignment.organization_id == actor.org_id, TaskAssignment.user_id == actor.user_id, TaskAssignment.status != "declined")
    child = aliased(Task)
    child_mine = (select(child.parent_task_id)
                  .join(TaskAssignment, and_(TaskAssignment.organization_id == child.organization_id, TaskAssignment.task_id == child.id))
                  .where(child.organization_id == actor.org_id, child.parent_task_id.is_not(None),
                         TaskAssignment.user_id == actor.user_id, TaskAssignment.status != "declined"))
    return or_(Task.author_id == actor.user_id, Task.curator_id == actor.user_id, Task.id.in_(mine), Task.id.in_(child_mine))


def _manage_access(p: Project) -> ProjectAccess:
    return ProjectAccess(created_by=p.created_by, lead_id=p.lead_id, department_id=p.department_id)


async def get_project(session: AsyncSession, org_id: uuid.UUID, project_id: uuid.UUID) -> Project:
    p = (await session.execute(select(Project).where(Project.organization_id == org_id, Project.id == project_id))).scalar_one_or_none()
    if p is None:
        raise DomainError("project_not_found", 404)
    return p


async def access_for(session: AsyncSession, org_id: uuid.UUID, actor: Actor, project: Project) -> ProjectAccess:
    base = _manage_access(project)
    if policy.can_manage_project(actor, base):
        return base
    seen = (await session.execute(select(Task.id).where(
        Task.organization_id == org_id, Task.project_id == project.id, Task.parent_task_id.is_(None),
        visible_task_cond(actor)).limit(1))).first() is not None
    return ProjectAccess(base.created_by, base.lead_id, base.department_id, is_participant=seen)


async def require_view(session, org_id, actor, project_id) -> tuple[Project, ProjectAccess]:
    project = await get_project(session, org_id, project_id)
    acc = await access_for(session, org_id, actor, project)
    if not policy.can_view_project(actor, acc):
        raise DomainError("project_not_found", 404)  # чужий проєкт не розкриває навіть своєї наявності
    return project, acc


async def require_manage(session, org_id, actor, project_id) -> Project:
    project, acc = await require_view(session, org_id, actor, project_id)
    if not policy.can_manage_project(actor, acc):
        raise DomainError("forbidden", 403)
    return project


# ---------------- статистика та списки ----------------
async def _stats(session: AsyncSession, org_id: uuid.UUID, ids: list[uuid.UUID], now: dt.datetime) -> dict:
    if not ids:
        return {}
    open_ = Task.status.not_in(task_rules.FINAL)
    rows = (await session.execute(
        select(Task.project_id,
               func.count().filter(Task.status != "cancelled").label("total"),
               func.count().filter(Task.status == "done").label("done"),
               func.count().filter(open_).label("open"),
               func.count().filter(and_(open_, Task.deadline < now)).label("overdue"),
               func.count().filter(Task.status == "needs_help").label("help"))
        .where(Task.organization_id == org_id, Task.parent_task_id.is_(None), Task.project_id.in_(ids))
        .group_by(Task.project_id))).all()
    return {r.project_id: {"total": r.total, "done": r.done, "open": r.open, "overdue": r.overdue, "help": r.help,
                           "pct": round(r.done * 100 / r.total) if r.total else 0} for r in rows}


_EMPTY_STATS = {"total": 0, "done": 0, "open": 0, "overdue": 0, "help": 0, "pct": 0}


async def _decorate(session, org_id, projects: list[Project], tz: str) -> list[dict]:
    now = utcnow()
    today = now.astimezone(ZoneInfo(tz)).date()
    stats = await _stats(session, org_id, [p.id for p in projects], now)
    user_ids = {p.lead_id for p in projects if p.lead_id}
    dept_ids = {p.department_id for p in projects if p.department_id}
    leads = {u.id: f"{u.last_name} {u.first_name}" for u in (await session.execute(
        select(User).where(User.organization_id == org_id, User.id.in_(user_ids)))).scalars()} if user_ids else {}
    depts = {d.id: d.name for d in (await session.execute(
        select(Department).where(Department.organization_id == org_id, Department.id.in_(dept_ids)))).scalars()} if dept_ids else {}
    out = []
    for p in projects:
        s = stats.get(p.id, _EMPTY_STATS)
        h = pr.health(status=p.status, total=s["total"], done=s["done"], open_=s["open"], overdue=s["overdue"],
                      help_=s["help"], deadline=p.deadline, today=today)
        out.append({"project": p, "stats": s, "health": h, "health_label": pr.HEALTH_LABELS[h], "health_class": pr.HEALTH_CLASS[h],
                    "lead": leads.get(p.lead_id), "department": depts.get(p.department_id)})
    return out


async def list_projects(session: AsyncSession, org_id: uuid.UUID, actor: Actor, tz: str, status: str = "active",
                        limit: int = 100) -> list[dict]:
    stmt = select(Project).where(Project.organization_id == org_id)
    if status in pr.STATUSES:
        stmt = stmt.where(Project.status == status)
    if not actor.is_owner:
        conds = [Project.lead_id == actor.user_id, Project.created_by == actor.user_id]
        if actor.is_dept_head and actor.department_id:
            conds.append(Project.department_id == actor.department_id)
        conds.append(Project.id.in_(select(Task.project_id).where(
            Task.organization_id == org_id, Task.project_id.is_not(None), Task.parent_task_id.is_(None), visible_task_cond(actor))))
        stmt = stmt.where(or_(*conds))
    order = case((Project.status == "active", 0), (Project.status == "completed", 1), else_=2)
    projects = list((await session.execute(stmt.order_by(order, Project.deadline.asc().nulls_last(), Project.name).limit(limit))).scalars())
    return await _decorate(session, org_id, projects, tz)


async def overview(session: AsyncSession, org_id: uuid.UUID, tz: str, department_id: uuid.UUID | None) -> list[dict]:
    """Активні проєкти організації або відділу для аналітики (без прив'язки до конкретної людини)."""
    stmt = select(Project).where(Project.organization_id == org_id, Project.status == "active")
    if department_id is not None:
        stmt = stmt.where(Project.department_id == department_id)
    projects = list((await session.execute(stmt.order_by(Project.deadline.asc().nulls_last(), Project.name).limit(100))).scalars())
    return await _decorate(session, org_id, projects, tz)


async def manageable_projects(session: AsyncSession, org_id: uuid.UUID, actor: Actor) -> list[Project]:
    """Активні проєкти, до яких людина може додавати завдання (для вибору у формах)."""
    stmt = select(Project).where(Project.organization_id == org_id, Project.status == "active")
    if not actor.is_owner:
        conds = [Project.lead_id == actor.user_id, Project.created_by == actor.user_id]
        if actor.is_dept_head and actor.department_id:
            conds.append(Project.department_id == actor.department_id)
        stmt = stmt.where(or_(*conds))
    return list((await session.execute(stmt.order_by(Project.name).limit(200))).scalars())


# ---------------- створення та зміни ----------------
def _clean(name: str | None, limit: int) -> str:
    value = " ".join((name or "").split())
    if not value or len(value) > limit:
        raise DomainError("invalid_input")
    return value


async def _check_lead(session, org_id, actor: Actor, lead_id: uuid.UUID) -> None:
    dept = (await session.execute(
        select(User.id, DepartmentMembership.department_id)
        .outerjoin(DepartmentMembership, and_(
            DepartmentMembership.organization_id == User.organization_id, DepartmentMembership.user_id == User.id))
        .where(User.organization_id == org_id, User.id == lead_id, User.is_active.is_(True)))).first()
    if dept is None:
        raise DomainError("member_not_found", 404)
    if not policy.can_set_curator(actor, dept[1]):
        raise DomainError("lead_not_allowed", 403)


async def _announce_lead(session, org_id, project: Project, actor_id: uuid.UUID) -> None:
    if project.lead_id and project.lead_id != actor_id:
        title, text = events.render_message("project.lead_assigned", title=project.name)
        await notif.emit(session, org_id, "project.lead_assigned", {project.lead_id}, title=title, text=text,
                         link=f"/projects/{project.id}", data={"project": {"id": str(project.id), "name": project.name}})


async def create_project(session: AsyncSession, org_id: uuid.UUID, actor: Actor, tz: str, *, name: str, description: str | None,
                         color: str, lead_id: uuid.UUID | None, department_id: uuid.UUID | None, deadline: dt.date | None,
                         template: str, audit_actor: AuditActor) -> Project:
    if not policy.can_create_project(actor):
        raise DomainError("forbidden", 403)
    name = _clean(name, 120)
    description = (description or "").strip() or None
    if description and len(description) > 4000:
        raise DomainError("invalid_input")
    if color not in pr.COLORS or template not in pr.TEMPLATES:
        raise DomainError("invalid_input")
    if not actor.is_owner:
        department_id = actor.department_id  # голова відділу створює проєкти лише у своєму відділі
    elif department_id is not None and not (await session.execute(select(Department.id).where(
            Department.organization_id == org_id, Department.id == department_id))).first():
        raise DomainError("department_not_found", 404)
    if deadline is not None and deadline < utcnow().astimezone(ZoneInfo(tz)).date():
        raise DomainError("deadline_in_past")
    lead_id = lead_id or actor.user_id
    if lead_id != actor.user_id:
        await _check_lead(session, org_id, actor, lead_id)
    project = Project(organization_id=org_id, name=name, description=description, color=color, status="active", lead_id=lead_id,
                      department_id=department_id, created_by=actor.user_id, deadline=deadline)
    session.add(project)
    await session.flush()
    audit.record(session, org_id, "project.created", "project", project.id, audit_actor,
                 {"name": name, "template": template, "deadline": deadline})
    await _announce_lead(session, org_id, project, actor.user_id)
    now = utcnow()
    for title, days_before in pr.TEMPLATES[template][1]:
        await tasks_service.create_task(
            session, org_id, actor, tz, title=title, description=None,
            deadline=pr.template_deadline(deadline, days_before, tz, now), priority="normal", department_id=project.department_id,
            curator_id=None, requires_report=False, assignee_ids=[], parent_task_id=None, audit_actor=audit_actor,
            project_id=project.id)
    return project


async def update_project(session: AsyncSession, org_id: uuid.UUID, actor: Actor, tz: str, project_id: uuid.UUID, fields: dict,
                         audit_actor: AuditActor) -> Project:
    project = await require_manage(session, org_id, actor, project_id)
    changes: dict = {}

    def put(attr, new):
        old = getattr(project, attr)
        if old != new:
            changes[attr] = (old, new)
            setattr(project, attr, new)

    if "name" in fields:
        put("name", _clean(fields["name"], 120))
    if "description" in fields:
        desc = (fields["description"] or "").strip() or None
        if desc and len(desc) > 4000:
            raise DomainError("invalid_input")
        put("description", desc)
    if "color" in fields:
        if fields["color"] not in pr.COLORS:
            raise DomainError("invalid_input")
        put("color", fields["color"])
    if "deadline" in fields:
        new = fields["deadline"]
        if new is not None and new != project.deadline and new < utcnow().astimezone(ZoneInfo(tz)).date():
            raise DomainError("deadline_in_past")
        put("deadline", new)
    if "department_id" in fields and fields["department_id"] != project.department_id:
        new = fields["department_id"]
        if not policy.can_set_project_department(actor, new):
            raise DomainError("forbidden", 403)
        if new is not None and not (await session.execute(select(Department.id).where(
                Department.organization_id == org_id, Department.id == new))).first():
            raise DomainError("department_not_found", 404)
        put("department_id", new)
    lead_changed = False
    if "lead_id" in fields and fields["lead_id"] != project.lead_id:
        if fields["lead_id"] is not None:
            await _check_lead(session, org_id, actor, fields["lead_id"])
        put("lead_id", fields["lead_id"])
        lead_changed = True
    if changes:
        project.updated_at = utcnow()
        audit.record(session, org_id, "project.lead_changed" if list(changes) == ["lead_id"] else "project.updated", "project",
                     project.id, audit_actor, changes)
        await session.flush()
        if lead_changed:
            await _announce_lead(session, org_id, project, actor.user_id)
    return project


_STATUS_FLOW = {  # дія: (дозволені початкові стани, новий стан, дія в журналі)
    "complete": (("active",), "completed", "project.completed"),
    "reopen": (("completed",), "active", "project.reopened"),
    "archive": (("active", "completed"), "archived", "project.archived"),
    "unarchive": (("archived",), "active", "project.unarchived"),
}


async def change_status(session: AsyncSession, org_id: uuid.UUID, actor: Actor, project_id: uuid.UUID, action: str,
                        audit_actor: AuditActor) -> Project:
    if action not in _STATUS_FLOW:
        raise DomainError("invalid_input")
    project = await require_manage(session, org_id, actor, project_id)
    allowed, new, audit_action = _STATUS_FLOW[action]
    if project.status not in allowed:
        raise DomainError("action_not_allowed", 409)
    if action == "complete":
        open_n = (await session.execute(select(func.count()).select_from(Task).where(
            Task.organization_id == org_id, Task.project_id == project.id, Task.parent_task_id.is_(None),
            Task.status.not_in(task_rules.FINAL)))).scalar_one()
        if open_n:  # як і з завданнями: результат підтверджує людина, а не автоматика
            raise DomainError("project_open_tasks", 409)
    old = project.status
    project.status, project.updated_at = new, utcnow()
    project.completed_at = utcnow() if new == "completed" else (None if action == "reopen" else project.completed_at)
    audit.record(session, org_id, audit_action, "project", project.id, audit_actor, {"from": old, "to": new, "name": project.name})
    await session.flush()
    return project


async def delete_project(session: AsyncSession, org_id: uuid.UUID, actor: Actor, project_id: uuid.UUID, audit_actor: AuditActor) -> None:
    project = await require_manage(session, org_id, actor, project_id)
    has_tasks = (await session.execute(select(Task.id).where(Task.organization_id == org_id, Task.project_id == project.id).limit(1))).first()
    if has_tasks:
        raise DomainError("project_has_tasks", 409)
    await session.delete(project)
    audit.record(session, org_id, "project.deleted", "project", project_id, audit_actor, {"name": project.name})
    await session.flush()


# ---------------- дошка ----------------
def _initials(first: str, last: str) -> str:
    return (first[:1] + last[:1]).upper()


async def _cards(session: AsyncSession, org_id: uuid.UUID, actor: Actor, tasks: list[Task], now: dt.datetime) -> list[dict]:
    if not tasks:
        return []
    ids = [t.id for t in tasks]
    by_task: dict = {}
    for tid, uid, st, fn, ln in (await session.execute(
            select(TaskAssignment.task_id, TaskAssignment.user_id, TaskAssignment.status, User.first_name, User.last_name)
            .join(User, and_(User.organization_id == TaskAssignment.organization_id, User.id == TaskAssignment.user_id))
            .where(TaskAssignment.organization_id == org_id, TaskAssignment.task_id.in_(ids))
            .order_by(TaskAssignment.created_at))).all():
        by_task.setdefault(tid, []).append((uid, st, fn, ln))
    kids = {r.parent_task_id: r for r in (await session.execute(
        select(Task.parent_task_id,
               func.count().label("total_all"),
               func.count().filter(Task.status != "cancelled").label("total"),
               func.count().filter(Task.status == "done").label("done"),
               func.count().filter(Task.status.not_in(task_rules.FINAL)).label("open"))
        .where(Task.organization_id == org_id, Task.parent_task_id.in_(ids)).group_by(Task.parent_task_id))).all()}
    cards = []
    for t in tasks:
        assigns = by_task.get(t.id, [])
        k = kids.get(t.id)
        access = TaskAccess(t.author_id, t.curator_id, t.department_id, frozenset(a[0] for a in assigns if a[1] != "declined"))
        ctx = tasks_service.make_ctx(actor, t, [(a[0], a[1]) for a in assigns], k.total_all if k else 0, k.open if k else 0, access)
        moves = pr.moves_for(ctx)
        cards.append({
            "task": t, "overdue": task_rules.is_overdue(t.status, t.deadline, now),
            "assignees": [{"name": f"{a[3]} {a[2]}", "initials": _initials(a[2], a[3]), "status": a[1]} for a in assigns if a[1] != "declined"],
            "progress": (k.done, k.total) if k and k.total else None,
            "moves": [{"to": to, "label": task_rules.STATUS_LABELS[to], "action": mv["action"], "note": mv["note"]} for to, mv in moves.items()],
            "moves_json": json.dumps({to: {"action": mv["action"], "note": mv["note"]} for to, mv in moves.items()}, ensure_ascii=False),
        })
    return cards


async def board(session: AsyncSession, org_id: uuid.UUID, actor: Actor, tz: str, project_id: uuid.UUID, *, mine: bool = False,
                assignee: uuid.UUID | None = None, priority: str = "", overdue: bool = False, q: str = "",
                show_cancelled: bool = False) -> dict:
    project, acc = await require_view(session, org_id, actor, project_id)
    manage = policy.can_manage_project(actor, acc)
    now = utcnow()
    stmt = select(Task).where(Task.organization_id == org_id, Task.project_id == project.id, Task.parent_task_id.is_(None))
    if not manage:
        stmt = stmt.where(visible_task_cond(actor))
    if not show_cancelled:
        stmt = stmt.where(Task.status != "cancelled")
    for person in ([actor.user_id] if mine else []) + ([assignee] if assignee else []):
        stmt = stmt.where(Task.id.in_(select(TaskAssignment.task_id).where(
            TaskAssignment.organization_id == org_id, TaskAssignment.user_id == person, TaskAssignment.status != "declined")))
    if priority in task_rules.PRIORITIES:
        stmt = stmt.where(Task.priority == priority)
    if overdue:
        stmt = stmt.where(Task.deadline < now, Task.status.not_in(task_rules.FINAL))
    for term in q.split()[:5]:
        stmt = stmt.where(func.lower(Task.title).like("%" + term.lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%", escape="\\"))
    rank = case(*[(Task.priority == k, v) for k, v in pr.PRIORITY_RANK.items()], else_=9)
    tasks = list((await session.execute(stmt.order_by(rank, Task.deadline.asc().nulls_last(), Task.created_at).limit(BOARD_LIMIT))).scalars())
    cards = await _cards(session, org_id, actor, tasks, now)
    statuses = list(pr.BOARD_COLUMNS) + (["cancelled"] if show_cancelled else [])
    columns = [{"status": s, "label": task_rules.STATUS_LABELS[s], "cards": [c for c in cards if c["task"].status == s]} for s in statuses]
    info = (await _decorate(session, org_id, [project], tz))[0]
    can_add = (policy.can_create_task(actor) and manage and project.status == "active")
    people = []
    if manage:
        people = [{"id": u["id"], "name": u["name"]} for u in await tasks_service.assignable_users(session, org_id, actor)]
    return {"info": info, "project": project, "manage": manage, "can_add": can_add, "columns": columns, "total_cards": len(cards),
            "truncated": len(cards) >= BOARD_LIMIT, "people": people}


async def move_task(session: AsyncSession, org_id: uuid.UUID, actor: Actor, project_id: uuid.UUID, task_id: uuid.UUID, to_status: str,
                    note: str | None, audit_actor: AuditActor) -> Task:
    """Переміщення картки = звичайна дія зі станового автомата завдання (з тими ж правами й поясненнями)."""
    project, _ = await require_view(session, org_id, actor, project_id)
    task = (await session.execute(select(Task).where(
        Task.organization_id == org_id, Task.id == task_id, Task.project_id == project.id, Task.parent_task_id.is_(None)))).scalar_one_or_none()
    if task is None:
        raise DomainError("not_found", 404)
    plan = pr.moves_for(await tasks_service.get_ctx(session, org_id, actor, task_id)).get(to_status)
    if plan is None:
        raise DomainError("move_not_allowed", 409)
    return await tasks_service.apply_action(session, org_id, actor, task_id, plan["action"], note, audit_actor)


async def quick_add_task(session: AsyncSession, org_id: uuid.UUID, actor: Actor, tz: str, project_id: uuid.UUID, *, title: str,
                         priority: str, deadline: dt.datetime | None, assignee_id: uuid.UUID | None,
                         audit_actor: AuditActor) -> Task:
    project = await require_manage(session, org_id, actor, project_id)
    return await tasks_service.create_task(
        session, org_id, actor, tz, title=title, description=None, deadline=deadline, priority=priority,
        department_id=project.department_id, curator_id=None, requires_report=False,
        assignee_ids=[assignee_id] if assignee_id else [], parent_task_id=None, audit_actor=audit_actor, project_id=project.id)
