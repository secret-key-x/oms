import datetime as dt
import uuid

from fastapi import APIRouter, Depends, Form, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.errors import DomainError
from app.modules.auth.service import AuthContext
from app.modules.departments import service as departments
from app.modules.permissions import policy
from app.modules.projects import rules as pr
from app.modules.projects import service as projects
from app.modules.tasks import service as tasks_service
from app.modules.tasks import rules as task_rules
from app.web.deps import audit_actor, csrf_protect, current, parse_uuid, redirect, render

router = APIRouter(dependencies=[Depends(csrf_protect)])


def _date(value: str) -> dt.date | None:
    value = (value or "").strip()
    if not value:
        return None
    try:
        return dt.date.fromisoformat(value)
    except ValueError:
        raise DomainError("invalid_input")


@router.get("/projects")
async def projects_page(request: Request, status: str = "active", ctx: AuthContext = Depends(current),
                        session: AsyncSession = Depends(get_session)):
    status = status if status in (*pr.STATUSES, "all") else "active"
    can_create = policy.can_create_project(ctx.actor)
    people = await tasks_service.assignable_users(session, ctx.actor.org_id, ctx.actor) if can_create else []
    depts = [r[0] for r in await departments.list_departments(session, ctx.actor.org_id)] if ctx.actor.is_owner else []
    rows = await projects.list_projects(session, ctx.actor.org_id, ctx.actor, ctx.tz, status)
    return render(request, "projects.html", ctx, rows=rows, status=status, can_create=can_create, people=people, depts=depts,
                  colors=pr.COLORS, status_labels={**pr.STATUS_LABELS, "all": "Усі"},
                  templates={k: v[0] for k, v in pr.TEMPLATES.items()})


@router.post("/projects")
async def create_project(name: str = Form(""), description: str = Form(""), color: str = Form(pr.DEFAULT_COLOR), lead_id: str = Form(""),
                         department_id: str = Form(""), deadline: str = Form(""), template: str = Form("empty"),
                         ctx: AuthContext = Depends(current), session: AsyncSession = Depends(get_session)):
    try:
        project = await projects.create_project(
            session, ctx.actor.org_id, ctx.actor, ctx.tz, name=name, description=description, color=color,
            lead_id=parse_uuid(lead_id), department_id=parse_uuid(department_id), deadline=_date(deadline), template=template,
            audit_actor=audit_actor(ctx))
        await session.commit()
    except DomainError as e:
        await session.rollback()
        if e.status == 403 and not policy.can_create_project(ctx.actor):
            raise
        return redirect("/projects", err=e.code)
    return redirect(f"/projects/{project.id}", msg="project_created")


@router.get("/projects/{project_id}")
async def project_page(project_id: uuid.UUID, request: Request, view: str = "board", mine: str = "", assignee: str = "",
                       priority: str = "", overdue: str = "", cancelled: str = "", q: str = "",
                       ctx: AuthContext = Depends(current), session: AsyncSession = Depends(get_session)):
    try:
        who = parse_uuid(assignee)
    except DomainError:
        who = None
    data = await projects.board(session, ctx.actor.org_id, ctx.actor, ctx.tz, project_id, mine=bool(mine), assignee=who,
                                priority=priority, overdue=bool(overdue), q=q, show_cancelled=bool(cancelled))
    depts = [r[0] for r in await departments.list_departments(session, ctx.actor.org_id)] if ctx.actor.is_owner else []
    return render(request, "project_board.html", ctx, b=data, view="list" if view == "list" else "board", colors=pr.COLORS,
                  filters={"mine": bool(mine), "assignee": who, "priority": priority, "overdue": bool(overdue),
                           "cancelled": bool(cancelled), "q": q}, depts=depts, priorities=task_rules.PRIORITIES)


def _back(project_id: uuid.UUID, msg: str | None = None, err: str | None = None):
    return redirect(f"/projects/{project_id}", msg=msg, err=err)


def _fail(project_id: uuid.UUID, e: DomainError):
    """Відсутність проєкту й відмова в правах це справжні 404 і 403. Решта помилок показується на сторінці проєкту."""
    if e.status == 404 or e.code == "forbidden":
        raise e
    return _back(project_id, err=e.code)


@router.post("/projects/{project_id}/move")
async def move_card(project_id: uuid.UUID, task_id: str = Form(...), to: str = Form(...), note: str = Form(""),
                    ctx: AuthContext = Depends(current), session: AsyncSession = Depends(get_session)):
    try:
        await projects.move_task(session, ctx.actor.org_id, ctx.actor, project_id, parse_uuid(task_id), to, note, audit_actor(ctx))
        await session.commit()
    except DomainError as e:
        await session.rollback()
        return _fail(project_id, e)
    return _back(project_id, msg="task_moved")


@router.post("/projects/{project_id}/tasks")
async def add_task(project_id: uuid.UUID, title: str = Form(""), priority: str = Form("normal"), deadline: str = Form(""),
                   assignee_id: str = Form(""), ctx: AuthContext = Depends(current), session: AsyncSession = Depends(get_session)):
    try:
        await projects.quick_add_task(session, ctx.actor.org_id, ctx.actor, ctx.tz, project_id, title=title, priority=priority,
                                      deadline=tasks_service.parse_local_deadline(deadline, ctx.tz),
                                      assignee_id=parse_uuid(assignee_id), audit_actor=audit_actor(ctx))
        await session.commit()
    except DomainError as e:
        await session.rollback()
        return _fail(project_id, e)
    return _back(project_id, msg="task_added")


@router.post("/projects/{project_id}/edit")
async def edit_project(project_id: uuid.UUID, name: str = Form(""), description: str = Form(""), color: str = Form(pr.DEFAULT_COLOR),
                       deadline: str = Form(""), lead_id: str = Form(""), department_id: str | None = Form(None),
                       ctx: AuthContext = Depends(current), session: AsyncSession = Depends(get_session)):
    try:
        fields = {"name": name, "description": description, "color": color, "deadline": _date(deadline), "lead_id": parse_uuid(lead_id)}
        if department_id is not None:
            fields["department_id"] = parse_uuid(department_id)
        await projects.update_project(session, ctx.actor.org_id, ctx.actor, ctx.tz, project_id, fields, audit_actor(ctx))
        await session.commit()
    except DomainError as e:
        await session.rollback()
        return _fail(project_id, e)
    return _back(project_id, msg="project_updated")


@router.post("/projects/{project_id}/status")
async def project_status(project_id: uuid.UUID, action: str = Form(...), ctx: AuthContext = Depends(current),
                         session: AsyncSession = Depends(get_session)):
    try:
        await projects.change_status(session, ctx.actor.org_id, ctx.actor, project_id, action, audit_actor(ctx))
        await session.commit()
    except DomainError as e:
        await session.rollback()
        return _fail(project_id, e)
    return _back(project_id, msg={"complete": "project_completed", "reopen": "project_reopened", "archive": "project_archived",
                                  "unarchive": "project_unarchived"}[action])


@router.post("/projects/{project_id}/delete")
async def delete_project(project_id: uuid.UUID, ctx: AuthContext = Depends(current), session: AsyncSession = Depends(get_session)):
    try:
        await projects.delete_project(session, ctx.actor.org_id, ctx.actor, project_id, audit_actor(ctx))
        await session.commit()
    except DomainError as e:
        await session.rollback()
        return _fail(project_id, e)
    return redirect("/projects", msg="project_deleted")
