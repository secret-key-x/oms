import datetime as dt
import uuid
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Form, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.errors import DomainError
from app.modules.auth.service import AuthContext
from app.modules.dashboard import calendar_utils as cu
from app.modules.departments import service as departments
from app.modules.meetings import rules
from app.modules.meetings import service as meetings
from app.modules.permissions import policy
from app.web.deps import audit_actor, csrf_protect, current, parse_uuid, redirect, render

router = APIRouter(dependencies=[Depends(csrf_protect)])


def _int(value: str, default: int | None = None) -> int:
    try:
        return int(str(value).strip())
    except ValueError:
        if default is not None and not str(value).strip():
            return default
        raise DomainError("invalid_input")


async def _form_context(session: AsyncSession, ctx: AuthContext) -> dict:
    depts = [r[0] for r in await departments.list_departments(session, ctx.actor.org_id)] if ctx.actor.is_owner else []
    today = dt.datetime.now(ZoneInfo(ctx.tz)).date()
    return {"depts": depts, "today_iso": today.isoformat(), "weekdays": cu.WEEKDAYS_SHORT_UK, "steps": rules.STEP_CHOICES}


@router.get("/meetings")
async def meetings_page(request: Request, ctx: AuthContext = Depends(current), session: AsyncSession = Depends(get_session)):
    rows = await meetings.list_meetings(session, ctx.actor.org_id, ctx.actor)
    return render(request, "meetings.html", ctx, rows=rows, can_create=policy.can_create_meeting(ctx.actor))


@router.get("/meetings/new")
async def new_meeting_page(request: Request, ctx: AuthContext = Depends(current), session: AsyncSession = Depends(get_session)):
    if not policy.can_create_meeting(ctx.actor):
        raise DomainError("forbidden", 403)
    return render(request, "meeting_new.html", ctx, form={}, **await _form_context(session, ctx))


@router.post("/meetings")
async def create_meeting(
    request: Request, title: str = Form(""), description: str = Form(""), kind: str = Form("team"),
    date_from: str = Form(""), date_to: str = Form(""), weekdays: list[str] = Form(default=[]),
    start_hour: str = Form("9"), end_hour: str = Form("21"), step: str = Form("60"), step_custom: str = Form(""),
    all_day: str = Form(""), department_id: str = Form(""), show_results: str = Form(""), ctx: AuthContext = Depends(current), session: AsyncSession = Depends(get_session),
):
    try:
        try:
            first = dt.date.fromisoformat(date_from.strip())
            last = dt.date.fromisoformat(date_to.strip()) if date_to.strip() else first
        except ValueError:
            raise DomainError("invalid_input", 400, "Вкажіть коректні дати")
        try:
            days = rules.expand_range(first, last, {_int(w) for w in weekdays} or set(range(7)))
        except ValueError as e:  # тексти правил уже українською
            raise DomainError("invalid_input", 400, str(e))
        if step == "custom":
            if not step_custom.strip():
                raise DomainError("invalid_input", 400, "Вкажіть свій крок у хвилинах")
            step_value = _int(step_custom)
        else:
            step_value = _int(step)
        hours = (0, 24) if all_day else (_int(start_hour), _int(end_hour))
        m = await meetings.create_meeting(
            session, ctx.actor.org_id, ctx.actor, ctx.tz, title=title, description=description, kind=kind, dates=days,
            start_hour=hours[0], end_hour=hours[1], step=step_value, department_id=parse_uuid(department_id),
            show_results=bool(show_results), audit_actor=audit_actor(ctx))
        await session.commit()
    except DomainError as e:
        await session.rollback()
        if e.status == 403 and not policy.can_create_meeting(ctx.actor):
            raise
        form = {"title": title, "description": description, "kind": kind, "date_from": date_from, "date_to": date_to,
                "weekdays": weekdays, "start_hour": start_hour, "end_hour": end_hour, "step": step, "step_custom": step_custom, "all_day": all_day,
                "department_id": department_id, "show_results": show_results, "submitted": True}
        return render(request, "meeting_new.html", ctx, status_code=400, form=form, flash_err=e.message,
                      **await _form_context(session, ctx))
    return redirect(f"/meetings/{m.id}", msg="meeting_created")


@router.get("/meetings/{meeting_id}")
async def meeting_page(meeting_id: uuid.UUID, request: Request, ctx: AuthContext = Depends(current),
                       session: AsyncSession = Depends(get_session)):
    d = await meetings.detail(session, ctx.actor.org_id, ctx.actor, meeting_id)
    return render(request, "meeting_detail.html", ctx, d=d)


def _fail(url: str, e: DomainError):
    if e.status == 404 or e.code == "forbidden":
        raise e
    return redirect(url, err=e.code)


@router.post("/meetings/{meeting_id}/respond")
async def respond(meeting_id: uuid.UUID, slots: list[str] = Form(default=[], alias="slot"), ctx: AuthContext = Depends(current),
                  session: AsyncSession = Depends(get_session)):
    url = f"/meetings/{meeting_id}"
    try:
        await meetings.respond_team(session, ctx.actor.org_id, ctx.actor, meeting_id, slots)
        await session.commit()
    except DomainError as e:
        await session.rollback()
        return _fail(url, e)
    return redirect(url, msg="meeting_saved")


@router.post("/meetings/{meeting_id}/status")
async def status(meeting_id: uuid.UUID, action: str = Form(...), ctx: AuthContext = Depends(current),
                 session: AsyncSession = Depends(get_session)):
    url = f"/meetings/{meeting_id}"
    try:
        await meetings.set_status(session, ctx.actor.org_id, ctx.actor, meeting_id, action, audit_actor(ctx))
        await session.commit()
    except DomainError as e:
        await session.rollback()
        return _fail(url, e)
    return redirect(url, msg="meeting_closed_ok" if action == "close" else "meeting_reopened")


@router.post("/meetings/{meeting_id}/finalize")
async def finalize(meeting_id: uuid.UUID, start: str = Form(...), length: str = Form(...), ctx: AuthContext = Depends(current),
                   session: AsyncSession = Depends(get_session)):
    url = f"/meetings/{meeting_id}"
    try:
        await meetings.finalize(session, ctx.actor.org_id, ctx.actor, meeting_id, _int(start), _int(length), audit_actor(ctx))
        await session.commit()
    except DomainError as e:
        await session.rollback()
        return _fail(url, e)
    return redirect(url, msg="meeting_finalized")


@router.post("/meetings/{meeting_id}/delete")
async def delete(meeting_id: uuid.UUID, ctx: AuthContext = Depends(current), session: AsyncSession = Depends(get_session)):
    try:
        await meetings.delete_meeting(session, ctx.actor.org_id, ctx.actor, meeting_id, audit_actor(ctx))
        await session.commit()
    except DomainError as e:
        await session.rollback()
        return _fail(f"/meetings/{meeting_id}", e)
    return redirect("/meetings", msg="meeting_deleted")
