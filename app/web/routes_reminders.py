"""Нагадування: плашки в завданнях і підзавданнях та шаблони Голови. Логіка в reminder_config, чисті правила в reminder_rules."""
import uuid

from fastapi import APIRouter, Depends, Form
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.errors import DomainError
from app.modules.auth.service import AuthContext
from app.modules.notifications import reminder_config as cfg
from app.web.deps import audit_actor, csrf_protect, current, redirect

router = APIRouter(dependencies=[Depends(csrf_protect)])


def _row(kind, offset, offset_unit, count, every, every_unit, to) -> tuple:
    return [kind], [offset], [offset_unit], [count], [every], [every_unit], [to]


async def _run(session: AsyncSession, url: str, action, *, strict: bool = False):
    """Виконує дію й коммітить. strict: відмова в правах це справжня помилка 403 (налаштування організації)."""
    try:
        await action()
        await session.commit()
    except ValueError:
        await session.rollback()
        return redirect(url, err="reminder_invalid")
    except DomainError as e:
        await session.rollback()
        if (e.status == 404 and e.code == "not_found") or (strict and e.code == "forbidden"):
            raise
        return redirect(url, err=e.code)
    return redirect(url, msg="reminders_saved")


# ---------------- плашки в завданні (і в підзавданні: це теж завдання) ----------------
@router.post("/tasks/{task_id}/reminders/add")
async def add_plate(task_id: uuid.UUID, template: str = Form(""), kind: str = Form("before"), offset: str = Form(""),
                    offset_unit: str = Form("m"), count: str = Form("1"), every: str = Form(""), every_unit: str = Form("m"),
                    to: str = Form("auto"), ctx: AuthContext = Depends(current), session: AsyncSession = Depends(get_session)):
    row = _row(kind, offset, offset_unit, count, every, every_unit, to)
    return await _run(session, f"/tasks/{task_id}", lambda: cfg.add_plate(
        session, ctx.actor.org_id, ctx.actor, task_id, template.strip(), row, audit_actor(ctx)))


@router.post("/tasks/{task_id}/reminders/reset")
async def reset_plates(task_id: uuid.UUID, ctx: AuthContext = Depends(current), session: AsyncSession = Depends(get_session)):
    return await _run(session, f"/tasks/{task_id}", lambda: cfg.reset_plates(
        session, ctx.actor.org_id, ctx.actor, task_id, audit_actor(ctx)))


@router.post("/tasks/{task_id}/reminders/{index}/delete")
async def delete_plate(task_id: uuid.UUID, index: int, ctx: AuthContext = Depends(current),
                       session: AsyncSession = Depends(get_session)):
    return await _run(session, f"/tasks/{task_id}", lambda: cfg.delete_plate(
        session, ctx.actor.org_id, ctx.actor, task_id, index, audit_actor(ctx)))


# ---------------- шаблони й значення за замовчуванням (Голова організації) ----------------
@router.post("/settings/reminders/default")
async def set_default(template: str = Form(""), ctx: AuthContext = Depends(current), session: AsyncSession = Depends(get_session)):
    return await _run(session, "/settings", lambda: cfg.set_default(
        session, ctx.actor.org_id, ctx.actor, template.strip(), audit_actor(ctx)), strict=True)


@router.post("/settings/reminders/templates")
async def create_template(name: str = Form(""), description: str = Form(""), kind: str = Form("before"), offset: str = Form(""),
                          offset_unit: str = Form("m"), count: str = Form("1"), every: str = Form(""), every_unit: str = Form("m"),
                          to: str = Form("auto"), ctx: AuthContext = Depends(current), session: AsyncSession = Depends(get_session)):
    row = _row(kind, offset, offset_unit, count, every, every_unit, to)
    return await _run(session, "/settings", lambda: cfg.create_template(
        session, ctx.actor.org_id, ctx.actor, name, description, row, audit_actor(ctx)), strict=True)


@router.post("/settings/reminders/templates/{template_id}/rules")
async def add_template_rule(template_id: str, kind: str = Form("before"), offset: str = Form(""), offset_unit: str = Form("m"),
                            count: str = Form("1"), every: str = Form(""), every_unit: str = Form("m"), to: str = Form("auto"),
                            ctx: AuthContext = Depends(current), session: AsyncSession = Depends(get_session)):
    row = _row(kind, offset, offset_unit, count, every, every_unit, to)
    return await _run(session, "/settings", lambda: cfg.add_template_rule(
        session, ctx.actor.org_id, ctx.actor, template_id, row, audit_actor(ctx)), strict=True)


@router.post("/settings/reminders/templates/{template_id}/rules/{index}/delete")
async def delete_template_rule(template_id: str, index: int, ctx: AuthContext = Depends(current),
                               session: AsyncSession = Depends(get_session)):
    return await _run(session, "/settings", lambda: cfg.delete_template_rule(
        session, ctx.actor.org_id, ctx.actor, template_id, index, audit_actor(ctx)), strict=True)


@router.post("/settings/reminders/templates/{template_id}/delete")
async def delete_template(template_id: str, ctx: AuthContext = Depends(current), session: AsyncSession = Depends(get_session)):
    return await _run(session, "/settings", lambda: cfg.delete_template(
        session, ctx.actor.org_id, ctx.actor, template_id, audit_actor(ctx)), strict=True)
