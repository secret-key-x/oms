import uuid

from fastapi import APIRouter, Depends, Form, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.db import get_session
from app.core.errors import DomainError
from app.modules.auth.service import AuthContext
from app.modules.departments import service as departments
from app.modules.notifications import service as notif
from app.modules.permissions import policy
from app.web.deps import audit_actor, csrf_protect, current, parse_uuid, redirect, render

router = APIRouter(dependencies=[Depends(csrf_protect)])


@router.get("/notifications")
async def notifications_page(request: Request, page: int = 1, ctx: AuthContext = Depends(current),
                             session: AsyncSession = Depends(get_session)):
    size, page = get_settings().page_size, max(page, 1)
    rows, total = await notif.list_notifications(session, ctx.actor.org_id, ctx.actor.user_id, size, (page - 1) * size)
    return render(request, "notifications.html", ctx, rows=rows, total=total, page=page,
                  pages=max((total + size - 1) // size, 1))


@router.post("/notifications/read-all")
async def read_all(ctx: AuthContext = Depends(current), session: AsyncSession = Depends(get_session)):
    await notif.mark_all_read(session, ctx.actor.org_id, ctx.actor.user_id)
    await session.commit()
    return redirect("/notifications", msg="notifications_read")


@router.post("/notifications/{notification_id}/open")
async def open_one(notification_id: uuid.UUID, ctx: AuthContext = Depends(current),
                   session: AsyncSession = Depends(get_session)):
    n = await notif.open_notification(session, ctx.actor.org_id, ctx.actor.user_id, notification_id)
    await session.commit()
    link = n.link if n.link and n.link.startswith("/") and not n.link.startswith("//") else "/notifications"
    return redirect(link)


# ---------- оголошення керівництва ----------
@router.get("/announcements")
async def announcements_page(request: Request, ctx: AuthContext = Depends(current),
                             session: AsyncSession = Depends(get_session)):
    if not (ctx.actor.is_owner or ctx.actor.is_dept_head):
        raise DomainError("forbidden", 403)
    depts = [r[0] for r in await departments.list_departments(session, ctx.actor.org_id,
                                                              policy.visible_department_scope(ctx.actor))]
    return render(request, "announcements.html", ctx, depts=depts, form={})


@router.post("/announcements")
async def send_announcement(request: Request, title: str = Form(""), text: str = Form(""), department_id: str = Form(""),
                            ctx: AuthContext = Depends(current), session: AsyncSession = Depends(get_session)):
    try:
        dept = parse_uuid(department_id)
        if not ctx.actor.is_owner and dept is None:
            dept = ctx.actor.department_id  # голова відділу пише лише своєму відділу
        n = await notif.send_announcement(session, ctx.actor.org_id, ctx.actor, title, text, dept, audit_actor(ctx))
        await session.commit()
    except DomainError as e:
        await session.rollback()
        if e.status == 403:
            raise
        depts = [r[0] for r in await departments.list_departments(session, ctx.actor.org_id,
                                                                  policy.visible_department_scope(ctx.actor))]
        return render(request, "announcements.html", ctx, status_code=400, flash_err=e.message, depts=depts,
                      form={"title": title, "text": text, "department_id": department_id})
    return redirect("/announcements", msg="announcement_sent")
