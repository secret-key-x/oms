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
from app.modules.notifications import reminder_config
from app.modules.notifications import reminders as rem
from app.web.deps import audit_actor, csrf_protect, current, parse_uuid, redirect, render

router = APIRouter(dependencies=[Depends(csrf_protect)])
SCOPES = ("mine", "managed")
STATUSES = ("open", "overdue", "closed", "all")


def _uuids(values: list[str]) -> list[uuid.UUID]:
    return [parse_uuid(v) for v in values if v]
# >>> dept-assignee:helper


def _split_dept(values: list[str], extra: str = "") -> tuple[list[str], list[str]]:
    """У списку «виконавців» відділ має вигляд dept:<id>. Повертає (люди, відділи)."""
    people = [v for v in values if v and not v.startswith("dept:")]
    depts = [v[5:] for v in values if v.startswith("dept:")] + ([extra] if extra else [])
    return people, depts
# <<< dept-assignee:helper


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
        user_values, dept_values = _split_dept(assignee_ids, delegate_department_id)
        if len(set(dept_values)) > 1:
            raise DomainError("invalid_input", 400, "Завдання можна доручити лише одному відділу")
        task = await tasks.create_task(
            session, ctx.actor.org_id, ctx.actor, ctx.tz, title=title, description=description,
            deadline=tasks.parse_local_deadline(deadline, ctx.tz), priority=priority,
            department_id=parse_uuid(department_id), curator_id=parse_uuid(curator_id),
            requires_report=bool(requires_report), assignee_ids=_uuids(user_values), parent_task_id=parent,
            audit_actor=audit_actor(ctx), project_id=parse_uuid(project_id),
            delegate_department_id=parse_uuid(dept_values[0]) if dept_values else None)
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
# >>> reminders-flex:view
    extra["rem"] = await reminder_cfg_view(session, ctx, d)
# <<< reminders-flex:view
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
        msg = "assignee_added"
        if user_id.startswith("dept:"):  # у списку виконавців обрано відділ
            await tasks.delegate_to_department(session, ctx.actor.org_id, ctx.actor, task_id, parse_uuid(user_id[5:]),
                                               audit_actor(ctx))
            msg = "task_delegated"
        else:
            await tasks.add_assignee(session, ctx.actor.org_id, ctx.actor, task_id, parse_uuid(user_id), audit_actor(ctx))
        await session.commit()
    except DomainError as e:
        if e.status == 404 and e.code == "not_found":
            raise
        return redirect(url, err=e.code)
    return redirect(url, msg=msg)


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


# >>> dept-assignee:remove
@router.post("/tasks/{task_id}/delegation/remove")
async def task_delegation_remove(task_id: uuid.UUID, ctx: AuthContext = Depends(current),
                                 session: AsyncSession = Depends(get_session)):
    """Знімає відділ із завдання (лише Голова організації)."""
    url = f"/tasks/{task_id}"
    try:
        await tasks.clear_delegation(session, ctx.actor.org_id, ctx.actor, task_id, audit_actor(ctx))
        await session.commit()
    except DomainError as e:
        await session.rollback()
        if (e.status == 404 and e.code == "not_found") or e.code == "forbidden":
            raise
        return redirect(url, err=e.code)
    return redirect(url, msg="task_delegation_removed")
# <<< dept-assignee:remove


# >>> reminders-flex:route
async def reminder_cfg_view(session: AsyncSession, ctx: AuthContext, d: dict) -> dict:
    return await reminder_config.task_view(session, ctx.actor.org_id, d["task"], ctx.tz, d["can_manage"])


@router.post("/tasks/{task_id}/reminders")
async def task_reminders(task_id: uuid.UUID, preset: str = Form(""), kind: list[str] = Form(default=[]),
                         offset: list[str] = Form(default=[]), offset_unit: list[str] = Form(default=[]),
                         count: list[str] = Form(default=[]), every: list[str] = Form(default=[]),
                         every_unit: list[str] = Form(default=[]), to: list[str] = Form(default=[]),
                         ctx: AuthContext = Depends(current), session: AsyncSession = Depends(get_session)):
    """Власні нагадування завдання: рядки форми або шаблон. Порожня форма означає «без нагадувань»."""
    url = f"/tasks/{task_id}"
    try:
        rules = rem.preset_rules(preset) if preset else rem.rows_to_rules(kind, offset, offset_unit, count, every, every_unit, to)
        await reminder_config.set_task_rules(session, ctx.actor.org_id, ctx.actor, task_id, rules, audit_actor(ctx))
        await session.commit()
    except ValueError:
        await session.rollback()
        return redirect(url, err="reminder_invalid")
    except DomainError as e:
        await session.rollback()
        if e.status == 404 and e.code == "not_found":
            raise
        return redirect(url, err=e.code)
    return redirect(url, msg="reminders_saved")
# <<< reminders-flex:route
