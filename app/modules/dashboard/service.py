import calendar
import datetime as dt
import uuid
from zoneinfo import ZoneInfo

from sqlalchemy import and_, extract, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Department, DepartmentMembership, TelegramAccount, Task, TaskAssignment, User
from app.models.base import utcnow
from app.modules.dashboard import calendar_utils as cu
from app.modules.permissions.policy import Actor
from app.modules.projects import service as projects_service
from app.modules.tasks import rules
from app.modules.tasks import service as tasks
from sqlalchemy import func as F

UPCOMING_DAYS = 7


def _stats_stmt(org_id: uuid.UUID, now: dt.datetime):
    """Статистика головних завдань по відділах одним запитом."""
    return (
        select(
            Task.department_id,
            F.count().filter(Task.status != "cancelled").label("total"),
            F.count().filter(Task.status == "done").label("done"),
            F.count().filter(and_(Task.status.not_in(rules.FINAL), Task.deadline < now)).label("overdue"),
            F.count().filter(Task.status == "needs_help").label("help"),
            F.count().filter(Task.status.not_in(rules.FINAL)).label("open"),
        )
        .where(Task.organization_id == org_id, Task.parent_task_id.is_(None))
        .group_by(Task.department_id)
    )


def _row_to_stats(row) -> dict:
    total, done = (row.total, row.done) if row else (0, 0)
    return {"total": total, "done": done, "open": row.open if row else 0, "overdue": row.overdue if row else 0,
            "help": row.help if row else 0, "pct": cu.progress_pct(done, total)}


async def _birthdays_today(session: AsyncSession, org_id: uuid.UUID, today: dt.date) -> list[dict]:
    conds = [and_(extract("month", User.birth_date) == today.month, extract("day", User.birth_date) == today.day)]
    if today.month == 2 and today.day == 28 and not calendar.isleap(today.year):
        conds.append(and_(extract("month", User.birth_date) == 2, extract("day", User.birth_date) == 29))
    rows = (await session.execute(
        select(User.first_name, User.last_name, User.group_name, TelegramAccount.username, Department.name)
        .outerjoin(TelegramAccount, and_(TelegramAccount.organization_id == User.organization_id,
                                         TelegramAccount.user_id == User.id))
        .outerjoin(DepartmentMembership, and_(DepartmentMembership.organization_id == User.organization_id,
                                              DepartmentMembership.user_id == User.id))
        .outerjoin(Department, and_(Department.organization_id == DepartmentMembership.organization_id,
                                    Department.id == DepartmentMembership.department_id))
        .where(User.organization_id == org_id, User.is_active.is_(True), or_(*conds))
        .order_by(User.last_name, User.first_name))).all()
    return [{"name": f"{r[1]} {r[0]}", "group": r[2], "username": r[3], "department": r[4]} for r in rows]


async def build_dashboard(session: AsyncSession, org_id: uuid.UUID, actor: Actor, tz: str) -> dict:
    now = utcnow()
    today = now.astimezone(ZoneInfo(tz)).date()
    mine_ids = select(TaskAssignment.task_id).where(
        TaskAssignment.organization_id == org_id, TaskAssignment.user_id == actor.user_id,
        TaskAssignment.status != "declined")
    open_mine = select(Task).where(Task.organization_id == org_id, Task.id.in_(mine_ids), Task.status.not_in(rules.FINAL))

    async def fetch(stmt):
        return await tasks.decorate(session, org_id, list((await session.execute(stmt)).scalars()), now)

    pending_stmt = (select(Task).join(TaskAssignment, and_(
        TaskAssignment.organization_id == Task.organization_id, TaskAssignment.task_id == Task.id))
        .where(Task.organization_id == org_id, TaskAssignment.user_id == actor.user_id,
               TaskAssignment.status == "pending", Task.status.not_in(rules.FINAL))
        .order_by(Task.deadline.asc().nulls_last()).limit(10))
    open_n, late_n = await tasks.my_counts(session, org_id, actor.user_id)
    out: dict = {
        "my": {
            "open": open_n, "late": late_n,
            "pending": await fetch(pending_stmt),
            "overdue": await fetch(open_mine.where(Task.deadline < now).order_by(Task.deadline).limit(5)),
            "upcoming": await fetch(open_mine.where(
                Task.deadline >= now, Task.deadline < now + dt.timedelta(days=UPCOMING_DAYS))
                .order_by(Task.deadline).limit(8)),
        },
        "dept": None, "org": None, "today": today,
        "projects": await projects_service.list_projects(session, org_id, actor, tz, "active", limit=6),
    }

    if actor.is_dept_head and actor.department_id:
        dept_name = (await session.execute(select(Department.name).where(
            Department.organization_id == org_id, Department.id == actor.department_id))).scalar_one_or_none()
        row = (await session.execute(_stats_stmt(org_id, now).where(Task.department_id == actor.department_id))).first()
        members = (await session.execute(select(func.count()).select_from(DepartmentMembership).where(
            DepartmentMembership.organization_id == org_id, DepartmentMembership.department_id == actor.department_id))).scalar_one()
        attention = select(Task).where(
            Task.organization_id == org_id, Task.department_id == actor.department_id, Task.status.not_in(rules.FINAL),
            or_(Task.status == "needs_help", Task.deadline < now)).order_by(Task.deadline.asc().nulls_last()).limit(8)
        out["dept"] = {"id": actor.department_id, "name": dept_name, "members": members, **_row_to_stats(row),
                       "attention": await fetch(attention)}

    if actor.is_owner:
        rows = {r.department_id: r for r in (await session.execute(_stats_stmt(org_id, now))).all()}
        depts = (await session.execute(select(Department.id, Department.name).where(
            Department.organization_id == org_id).order_by(Department.name))).all()
        dept_rows = [{"id": d.id, "name": d.name, **_row_to_stats(rows.get(d.id))} for d in depts]
        if None in rows:
            dept_rows.append({"id": None, "name": "Без відділу", **_row_to_stats(rows[None])})
        total = sum(r["total"] for r in dept_rows)
        done = sum(r["done"] for r in dept_rows)
        critical = select(Task).where(
            Task.organization_id == org_id, Task.status.not_in(rules.FINAL),
            or_(Task.status == "needs_help", and_(Task.priority == "critical", Task.deadline < now))
        ).order_by(Task.deadline.asc().nulls_last()).limit(8)
        out["org"] = {
            "total": total, "done": done, "pct": cu.progress_pct(done, total),
            "overdue": sum(r["overdue"] for r in dept_rows), "help": sum(r["help"] for r in dept_rows),
            "departments": dept_rows, "critical": await fetch(critical),
            "birthdays": await _birthdays_today(session, org_id, today),
            "members": (await session.execute(select(func.count(User.id)).where(
                User.organization_id == org_id, User.is_active.is_(True)))).scalar_one(),
        }
    return out


async def month_view(session: AsyncSession, org_id: uuid.UUID, actor: Actor, tz: str, year: int, month: int,
                     scope: str) -> dict:
    today = utcnow().astimezone(ZoneInfo(tz)).date()
    start, end = cu.month_bounds_utc(year, month, tz)
    items = await tasks.calendar_tasks(session, org_id, actor, scope, start, end)
    by_day: dict[dt.date, list[dict]] = {}
    for it in items:
        t = it["task"]
        local = t.deadline.astimezone(ZoneInfo(tz))
        by_day.setdefault(local.date(), []).append({
            "kind": "task", "id": t.id, "title": t.title, "status": t.status, "overdue": it["overdue"],
            "time": local.strftime("%H:%M"), "assignees": it["assignees"]})
    if actor.is_owner:  # дні народження бачить Голова організації
        people = (await session.execute(select(User.first_name, User.last_name, User.birth_date).where(
            User.organization_id == org_id, User.is_active.is_(True), User.birth_date.is_not(None),
            extract("month", User.birth_date) == month))).all()
        for fn, ln, bd in people:
            m, d = cu.birthday_key(bd, year)
            if m == month:
                by_day.setdefault(dt.date(year, m, d), []).append({"kind": "birthday", "title": f"{ln} {fn}"})
    weeks = cu.month_weeks(year, month)
    agenda = [{"day": d, "label": cu.format_day(d), "entries": by_day[d]} for d in sorted(by_day)]
    prev_y, prev_m = cu.shift_month(year, month, -1)
    next_y, next_m = cu.shift_month(year, month, 1)
    return {
        "year": year, "month": month, "title": f"{cu.MONTHS_UK[month - 1].capitalize()} {year}", "weeks": weeks,
        "by_day": by_day, "agenda": agenda, "today": today, "weekdays": cu.WEEKDAYS_SHORT_UK,
        "prev": f"{prev_y}-{prev_m:02d}", "next": f"{next_y}-{next_m:02d}", "current": f"{today.year}-{today.month:02d}",
        "total": len(items),
    }
