import datetime as dt
import uuid
from zoneinfo import ZoneInfo

from sqlalchemy import and_, extract, func, literal_column, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Department, Task, TaskAssignment, User
from app.models.base import utcnow
from app.modules.analytics import helpers as h
from app.modules.tasks import rules

MAX_EXPORT_ROWS = 10_000


def _scope(org_id: uuid.UUID, department_id: uuid.UUID | None, top_level: bool = True) -> list:
    cond = [Task.organization_id == org_id]
    if top_level:
        cond.append(Task.parent_task_id.is_(None))
    if department_id is not None:
        cond.append(Task.department_id == department_id)
    return cond


def _done_in(since):
    return and_(Task.status == "done", Task.completed_at >= since)


def _on_time(since):
    return and_(_done_in(since), Task.deadline.is_not(None), Task.completed_at <= Task.deadline)


def _with_deadline(since):
    return and_(_done_in(since), Task.deadline.is_not(None))


async def build(session: AsyncSession, org_id: uuid.UUID, tz: str, days: int, department_id: uuid.UUID | None,
                include_departments: bool) -> dict:
    now = utcnow()
    since = now - dt.timedelta(days=days)
    scope = _scope(org_id, department_id)
    open_ = Task.status.not_in(rules.FINAL)

    k = (await session.execute(select(
        func.count().filter(Task.created_at >= since).label("created"),
        func.count().filter(_done_in(since)).label("completed"),
        func.count().filter(_with_deadline(since)).label("with_deadline"),
        func.count().filter(_on_time(since)).label("on_time"),
        func.avg(extract("epoch", Task.completed_at - Task.created_at)).filter(_done_in(since)).label("avg_sec"),
        func.count().filter(and_(open_, Task.deadline < now)).label("overdue"),
        func.count().filter(Task.status == "needs_help").label("help"),
        func.count().filter(open_).label("open"),
    ).where(*scope))).one()
    declines = (await session.execute(
        select(func.count()).select_from(TaskAssignment)
        .join(Task, and_(Task.organization_id == TaskAssignment.organization_id, Task.id == TaskAssignment.task_id))
        .where(TaskAssignment.organization_id == org_id, TaskAssignment.status == "declined",
               TaskAssignment.responded_at >= since, *_scope(org_id, department_id, top_level=False)[1:]))).scalar_one()
    kpi = {
        "created": k.created, "completed": k.completed, "open": k.open, "overdue": k.overdue, "help": k.help,
        "on_time_pct": h.pct(k.on_time, k.with_deadline), "with_deadline": k.with_deadline,
        "avg_days": round((k.avg_sec or 0) / 86400, 1), "declines": declines,
    }

    dist = dict((await session.execute(
        select(Task.status, func.count()).where(*scope, or_(Task.created_at >= since, open_)).group_by(Task.status))).all())
    statuses = [{"key": s, "label": rules.STATUS_LABELS[s], "n": dist.get(s, 0)} for s in rules.STATUSES]

    local_today = now.astimezone(ZoneInfo(tz)).date()
    starts = h.week_starts(local_today, min(max(days // 7, 4), 26))
    since_week = dt.datetime.combine(starts[0], dt.time.min, tzinfo=ZoneInfo(tz)).astimezone(dt.timezone.utc)
    wk_created = func.date_trunc("week", func.timezone(tz, Task.created_at))
    wk_done = func.date_trunc("week", func.timezone(tz, Task.completed_at))
    created = {r[0].date(): r[1] for r in (await session.execute(
        select(wk_created, func.count()).where(*scope, Task.created_at >= since_week).group_by(literal_column("1")))).all()}
    done = {r[0].date(): r[1] for r in (await session.execute(
        select(wk_done, func.count()).where(*scope, Task.status == "done", Task.completed_at >= since_week)
        .group_by(literal_column("1")))).all()}
    created_series, done_series = [created.get(w, 0) for w in starts], [done.get(w, 0) for w in starts]
    weekly = {"labels": [w.strftime("%d.%m") for w in starts], "created": created_series, "done": done_series,
              "bars": h.bar_geometry(created_series, done_series)}

    departments = []
    if include_departments:
        rows = {r.department_id: r for r in (await session.execute(
            select(Task.department_id,
                   func.count().filter(open_).label("open"),
                   func.count().filter(and_(open_, Task.deadline < now)).label("overdue"),
                   func.count().filter(_done_in(since)).label("completed"),
                   func.count().filter(_with_deadline(since)).label("with_deadline"),
                   func.count().filter(_on_time(since)).label("on_time"))
            .where(Task.organization_id == org_id, Task.parent_task_id.is_(None)).group_by(Task.department_id))).all()}
        names = (await session.execute(select(Department.id, Department.name).where(
            Department.organization_id == org_id).order_by(Department.name))).all()
        for dept_id, name in [*names, (None, "Без відділу")]:
            r = rows.get(dept_id)
            if r is None and dept_id is None:
                continue
            departments.append({"id": dept_id, "name": name, "open": r.open if r else 0, "overdue": r.overdue if r else 0,
                                "completed": r.completed if r else 0,
                                "on_time_pct": h.pct(r.on_time, r.with_deadline) if r else 0})

    active = and_(TaskAssignment.status.in_(("pending", "accepted")), open_)
    people_rows = (await session.execute(
        select(User.id, User.first_name, User.last_name,
               func.count().filter(active).label("open"),
               func.count().filter(and_(active, Task.deadline < now)).label("overdue"),
               func.count().filter(and_(TaskAssignment.status == "accepted", _done_in(since))).label("done"),
               func.count().filter(and_(TaskAssignment.status == "declined", TaskAssignment.responded_at >= since)).label("declined"))
        .select_from(TaskAssignment)
        .join(Task, and_(Task.organization_id == TaskAssignment.organization_id, Task.id == TaskAssignment.task_id))
        .join(User, and_(User.organization_id == TaskAssignment.organization_id, User.id == TaskAssignment.user_id))
        .where(TaskAssignment.organization_id == org_id, User.is_active.is_(True),
               *_scope(org_id, department_id, top_level=False)[1:])
        .group_by(User.id, User.first_name, User.last_name)
        .order_by(func.count().filter(active).desc(), User.last_name).limit(50))).all()
    people = [{"name": f"{r.last_name} {r.first_name}", "open": r.open, "overdue": r.overdue, "done": r.done, "declined": r.declined}
              for r in people_rows]
    return {"days": days, "kpi": kpi, "statuses": statuses, "status_max": max([s["n"] for s in statuses] + [1]),
            "weekly": weekly, "departments": departments, "people": people}


async def export_rows(session: AsyncSession, org_id: uuid.UUID, tz: str, days: int, department_id: uuid.UUID | None) -> list[list]:
    """Рядки для CSV: усі завдання (з підзавданнями) за період або ще відкриті."""
    now = utcnow()
    since = now - dt.timedelta(days=days)
    zone = ZoneInfo(tz)
    fmt = lambda v: v.astimezone(zone).strftime("%Y-%m-%d %H:%M") if v else ""
    tasks = list((await session.execute(
        select(Task).where(*_scope(org_id, department_id, top_level=False),
                           or_(Task.created_at >= since, Task.status.not_in(rules.FINAL)))
        .order_by(Task.created_at.desc()).limit(MAX_EXPORT_ROWS))).scalars())
    ids = [t.id for t in tasks]
    titles = {t.id: t.title for t in tasks}
    missing_parents = {t.parent_task_id for t in tasks if t.parent_task_id and t.parent_task_id not in titles}
    if missing_parents:
        titles.update({r.id: r.title for r in (await session.execute(
            select(Task.id, Task.title).where(Task.organization_id == org_id, Task.id.in_(missing_parents)))).all()})
    assignees: dict = {}
    if ids:
        for tid, fn, ln in (await session.execute(
                select(TaskAssignment.task_id, User.first_name, User.last_name)
                .join(User, and_(User.organization_id == TaskAssignment.organization_id, User.id == TaskAssignment.user_id))
                .where(TaskAssignment.organization_id == org_id, TaskAssignment.task_id.in_(ids),
                       TaskAssignment.status != "declined"))).all():
            assignees.setdefault(tid, []).append(f"{ln} {fn}")
    dept_names = {d.id: d.name for d in (await session.execute(select(Department.id, Department.name).where(
        Department.organization_id == org_id))).all()}
    return [[t.title, titles.get(t.parent_task_id, ""), rules.STATUS_LABELS[t.status], rules.PRIORITY_LABELS[t.priority],
             dept_names.get(t.department_id, ""), "; ".join(assignees.get(t.id, [])), fmt(t.deadline), fmt(t.created_at),
             fmt(t.completed_at), "так" if rules.is_overdue(t.status, t.deadline, now) else "ні"] for t in tasks]


EXPORT_HEADER = ["Назва", "Головне завдання", "Статус", "Пріоритет", "Відділ", "Виконавці", "Дедлайн", "Створено", "Виконано", "Прострочено"]
