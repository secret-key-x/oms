import uuid

from fastapi import APIRouter, Depends, Form, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.db import get_session
from app.core.errors import DomainError
from app.modules.auth.service import AuthContext
from app.modules.departments import service as departments
from app.modules.permissions import policy
from app.modules.projects import service as projects_service
from app.modules.tasks import service as tasks
from app.modules.attachments import service as attachments_service
from app.web.deps import audit_actor, csrf_protect, current, parse_uuid, redirect, render

router = APIRouter(dependencies=[Depends(csrf_protect)])
SCOPES = ("mine", "managed")
STATUSES = ("open", "overdue", "closed", "all")


def _uuids(values: list[str]) -> list[uuid.UUID]:
    return [parse_uuid(v) for v in values if v]


@router.get("/tasks")
async def tasks_page(request: Request, scope: str = "mine", status: str = "open", q: str = "", page: int = 1,
                     ctx: AuthContext = Depends(current), session: AsyncSession = Depends(get_session)):
    scope = scope if scope in SCOPES else "mine"
    status = status if status in STATUSES else "open"
    size, page = get_settings().page_size, max(page, 1)
    items, total = await tasks.list_tasks(session, ctx.actor.org_id, ctx.actor, scope=scope, status=status, q=q,
                                          limit=size, offset=(page - 1) * size)
    return render(request, "tasks.html", ctx, items=items, total=total, scope=scope, status=status, q=q, page=page,
                  pages=max((total + size - 1) // size, 1), can_create=policy.can_create_task(ctx.actor))


async def _form_context(session: AsyncSession, ctx: AuthContext) -> dict:
    people = await tasks.assignable_users(session, ctx.actor.org_id, ctx.actor)
    depts = [r[0] for r in await departments.list_departments(session, ctx.actor.org_id)] if ctx.actor.is_owner else []
    return {"people": people, "depts": depts, "projects_list": await projects_service.manageable_projects(session, ctx.actor.org_id, ctx.actor)}


@router.get("/tasks/new")
async def new_task_page(request: Request, ctx: AuthContext = Depends(current),
                        session: AsyncSession = Depends(get_session)):
    if not policy.can_create_task(ctx.actor):
        raise DomainError("forbidden", 403)
    return render(request, "task_new.html", ctx, form={}, **await _form_context(session, ctx))


@router.post("/tasks")
async def create_task(
    request: Request, title: str = Form(""), description: str = Form(""), deadline: str = Form(""),
    priority: str = Form("normal"), department_id: str = Form(""), curator_id: str = Form(""),
    requires_report: str = Form(""), assignee_ids: list[str] = Form(default=[]), parent_task_id: str = Form(""),
    project_id: str = Form(""), delegate_department_id: str = Form(""),
    ctx: AuthContext = Depends(current), session: AsyncSession = Depends(get_session),
):
    parent = None
    try:
        parent = parse_uuid(parent_task_id)
        delegate_to = parse_uuid(delegate_department_id) if ctx.actor.is_owner else None  # лише Голова передає відділу
        task = await tasks.create_task(
            session, ctx.actor.org_id, ctx.actor, ctx.tz, title=title, description=description,
            deadline=tasks.parse_local_deadline(deadline, ctx.tz), priority=priority,
            department_id=delegate_to or parse_uuid(department_id), curator_id=parse_uuid(curator_id),
            requires_report=bool(requires_report), assignee_ids=_uuids(assignee_ids), parent_task_id=parent,
            audit_actor=audit_actor(ctx), project_id=parse_uuid(project_id), delegate=bool(delegate_to))
        await session.commit()
    except DomainError as e:
        await session.rollback()
        if parent:  # коротка форма підзавдання: повертаємось на головне завдання
            return redirect(f"/tasks/{parent}", err=e.code)
        if e.status == 403 and not policy.can_create_task(ctx.actor):
            raise
        form = {"title": title, "description": description, "deadline": deadline, "priority": priority,
                "department_id": department_id, "curator_id": curator_id, "requires_report": bool(requires_report),
                "assignee_ids": assignee_ids, "project_id": project_id, "delegate_department_id": delegate_department_id}
        return render(request, "task_new.html", ctx, status_code=400, form=form, flash_err=e.message,
                      **await _form_context(session, ctx))
    return redirect(f"/tasks/{task.id}", msg="subtask_created" if parent else "task_created")


@router.get("/tasks/{task_id}")
async def task_detail(task_id: uuid.UUID, request: Request, ctx: AuthContext = Depends(current),
                      session: AsyncSession = Depends(get_session)):
    d = await tasks.get_detail(session, ctx.actor.org_id, ctx.actor, task_id)
    extra = await _form_context(session, ctx) if d["can_manage"] else {"people": [], "depts": [], "projects_list": []}
    active = {a["user_id"] for a in d["assignees"] if a["status"] != "declined"}
    extra["people_all"] = extra["people"]
    extra["people"] = [p for p in extra["people"] if p["id"] not in active]
    extra["att"] = await attachments_service.for_detail(session, ctx.actor.org_id, ctx.actor, d)
    return render(request, "task_detail.html", ctx, d=d, **extra)


@router.post("/tasks/{task_id}/action")
async def task_action(task_id: uuid.UUID, action: str = Form(...), note: str = Form(""),
                      ctx: AuthContext = Depends(current), session: AsyncSession = Depends(get_session)):
    url = f"/tasks/{task_id}"
    try:
        await tasks.apply_action(session, ctx.actor.org_id, ctx.actor, task_id, action, note, audit_actor(ctx))
        await session.commit()
    except DomainError as e:
        if e.status == 404:
            raise
        return redirect(url, err=e.code)
    return redirect(url, msg=f"action_{action}")


@router.post("/tasks/{task_id}/edit")
async def task_edit(task_id: uuid.UUID, title: str = Form(""), description: str = Form(""), deadline: str = Form(""),
                    priority: str = Form("normal"), curator_id: str | None = Form(None), requires_report: str = Form(""),
                    ctx: AuthContext = Depends(current), session: AsyncSession = Depends(get_session)):
    url = f"/tasks/{task_id}"
    try:
        fields = {"title": title, "description": description, "priority": priority,
                  "deadline": tasks.parse_local_deadline(deadline, ctx.tz), "requires_report": bool(requires_report)}
        if curator_id is not None:
            fields["curator_id"] = parse_uuid(curator_id)
        await tasks.update_task(session, ctx.actor.org_id, ctx.actor, task_id, fields, audit_actor(ctx))
        await session.commit()
    except DomainError as e:
        if e.status == 404:
            raise
        return redirect(url, err=e.code)
    return redirect(url, msg="task_updated")


@router.post("/tasks/{task_id}/assignees")
async def task_add_assignee(task_id: uuid.UUID, user_id: str = Form(...), ctx: AuthContext = Depends(current),
                            session: AsyncSession = Depends(get_session)):
    url = f"/tasks/{task_id}"
    try:
        await tasks.add_assignee(session, ctx.actor.org_id, ctx.actor, task_id, parse_uuid(user_id), audit_actor(ctx))
        await session.commit()
    except DomainError as e:
        if e.status == 404 and e.code == "not_found":
            raise
        return redirect(url, err=e.code)
    return redirect(url, msg="assignee_added")


@router.post("/tasks/{task_id}/assignees/{user_id}/remove")
async def task_remove_assignee(task_id: uuid.UUID, user_id: uuid.UUID, ctx: AuthContext = Depends(current),
                               session: AsyncSession = Depends(get_session)):
    url = f"/tasks/{task_id}"
    try:
        await tasks.remove_assignee(session, ctx.actor.org_id, ctx.actor, task_id, user_id, audit_actor(ctx))
        await session.commit()
    except DomainError as e:
        if e.status == 404:
            raise
        return redirect(url, err=e.code)
    return redirect(url, msg="assignee_removed")


@router.post("/tasks/{task_id}/comments")
async def task_comment(task_id: uuid.UUID, body: str = Form(""), ctx: AuthContext = Depends(current),
                       session: AsyncSession = Depends(get_session)):
    url = f"/tasks/{task_id}"
    try:
        await tasks.add_comment(session, ctx.actor.org_id, ctx.actor, task_id, body)
        await session.commit()
    except DomainError as e:
        if e.status == 404:
            raise
        return redirect(url, err=e.code)
    return redirect(url, msg="comment_added")


@router.post("/tasks/{task_id}/project")
async def task_set_project(task_id: uuid.UUID, project_id: str = Form(""), ctx: AuthContext = Depends(current),
                           session: AsyncSession = Depends(get_session)):
    url = f"/tasks/{task_id}"
    try:
        await tasks.set_task_project(session, ctx.actor.org_id, ctx.actor, task_id, parse_uuid(project_id), audit_actor(ctx))
        await session.commit()
    except DomainError as e:
        if e.status == 404 and e.code == "not_found":
            raise
        return redirect(url, err=e.code)
    return redirect(url, msg="task_project_changed")


# >>> delegate-feature:route
@router.post("/tasks/{task_id}/delegate")
async def task_delegate(task_id: uuid.UUID, department_id: str = Form(...), ctx: AuthContext = Depends(current),
                        session: AsyncSession = Depends(get_session)):
    """Голова організації передає завдання відділу: голова відділу отримує сповіщення."""
    url = f"/tasks/{task_id}"
    try:
        await tasks.delegate_to_department(session, ctx.actor.org_id, ctx.actor, task_id, parse_uuid(department_id),
                                           audit_actor(ctx))
        await session.commit()
    except DomainError as e:
        await session.rollback()
        if (e.status == 404 and e.code == "not_found") or e.code == "forbidden":
            raise
        return redirect(url, err=e.code)
    return redirect(url, msg="task_delegated")
# <<< delegate-feature:route
