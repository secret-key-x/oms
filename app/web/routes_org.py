import uuid
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.db import get_session
from app.core.errors import DomainError
from app.core.ratelimit import RateLimiter
from app.modules.auth import service as auth_service
from app.core.normalize import normalize_username, parse_date
from app.models import Department, User
from app.modules.api_keys import service as keys
from app.modules.auth.service import AuthContext
from app.modules.departments import service as departments
from app.modules.members import service as members
from app.modules.permissions import policy
from app.modules.birthdays.settings import parse_settings as parse_birthday_settings
from app.modules.dashboard import service as dashboard
from app.modules.notifications import reminder_config
from app.modules.notifications import reminders as rem
from app.modules.notifications import service as notif
from app.models import Organization
from app.modules.audit import service as audit_service
from app.web.deps import audit_actor, csrf_protect, current, parse_uuid, redirect, render

router = APIRouter(dependencies=[Depends(csrf_protect)])


def _parse_telegram_id(raw: str) -> int | None:
    raw = raw.strip()
    if not raw:
        return None
    if not raw.isascii() or not raw.isdigit() or not (0 < int(raw) < 2**53):
        raise DomainError("invalid_input")
    return int(raw)


def _safe_next(value: str, default: str = "/members") -> str:
    return value if value.startswith("/") and not value.startswith("//") else default


def _require(allowed: bool) -> None:
    if not allowed:
        raise DomainError("forbidden", 403)


@router.get("/")
async def home(request: Request, ctx: AuthContext = Depends(current), session: AsyncSession = Depends(get_session)):
    dash = await dashboard.build_dashboard(session, ctx.actor.org_id, ctx.actor, ctx.tz)
    return render(request, "home.html", ctx, dash=dash)


# ---------- відділи ----------
@router.get("/departments")
async def departments_page(request: Request, ctx: AuthContext = Depends(current),
                           session: AsyncSession = Depends(get_session)):
    rows = await departments.list_departments(session, ctx.actor.org_id, policy.visible_department_scope(ctx.actor))
    return render(request, "departments.html", ctx, rows=rows,
                  can_create=policy.can_create_department(ctx.actor))


@router.post("/departments")
async def create_department(name: str = Form(...), description: str = Form(""),
                            ctx: AuthContext = Depends(current), session: AsyncSession = Depends(get_session)):
    _require(policy.can_create_department(ctx.actor))
    try:
        d = await departments.create_department(session, ctx.actor.org_id, name, description, audit_actor(ctx))
        await session.commit()
    except DomainError as e:
        return redirect("/departments", err=e.code)
    return redirect(f"/departments/{d.id}", msg="department_created")


@router.get("/departments/{dept_id}")
async def department_page(dept_id: uuid.UUID, request: Request, ctx: AuthContext = Depends(current),
                          session: AsyncSession = Depends(get_session)):
    # чужий відділ для не-голови: 404, щоб не розкривати саму його наявність
    if not policy.can_view_department(ctx.actor, dept_id):
        raise DomainError("not_found", 404)
    dept = await departments.get_department(session, ctx.actor.org_id, dept_id)
    people, _ = await members.list_members(session, ctx.actor.org_id, department_id=dept_id, limit=200)
    manage = policy.can_manage_members(ctx.actor)
    all_depts = [r[0] for r in await departments.list_departments(session, ctx.actor.org_id)] if manage else []
    free_users = await members.users_without_department(session, ctx.actor.org_id) if manage else []
    return render(request, "department_detail.html", ctx, dept=dept, people=people, manage=manage,
                  all_depts=all_depts, free_users=free_users)


@router.post("/departments/{dept_id}/delete")
async def delete_department(dept_id: uuid.UUID, ctx: AuthContext = Depends(current),
                            session: AsyncSession = Depends(get_session)):
    _require(policy.can_delete_department(ctx.actor))
    try:
        await departments.delete_department(session, ctx.actor.org_id, dept_id, audit_actor(ctx))
        await session.commit()
    except DomainError as e:
        return redirect(f"/departments/{dept_id}", err=e.code)
    return redirect("/departments", msg="department_deleted")


@router.post("/departments/{dept_id}/head")
async def set_head(dept_id: uuid.UUID, user_id: str = Form(""), ctx: AuthContext = Depends(current),
                   session: AsyncSession = Depends(get_session)):
    _require(policy.can_assign_head(ctx.actor))
    try:
        uid = parse_uuid(user_id)
        await departments.set_head(session, ctx.actor.org_id, dept_id, uid, audit_actor(ctx))
        await session.commit()
    except DomainError as e:
        return redirect(f"/departments/{dept_id}", err=e.code)
    return redirect(f"/departments/{dept_id}", msg="head_set" if uid else "head_cleared")


@router.post("/departments/{dept_id}/members")
async def add_member_to_department(dept_id: uuid.UUID, user_id: str = Form(...), ctx: AuthContext = Depends(current),
                                   session: AsyncSession = Depends(get_session)):
    _require(policy.can_manage_members(ctx.actor))
    try:
        await members.set_department(session, ctx.actor.org_id, parse_uuid(user_id), dept_id, audit_actor(ctx))
        await session.commit()
    except DomainError as e:
        return redirect(f"/departments/{dept_id}", err=e.code)
    return redirect(f"/departments/{dept_id}", msg="member_added")


# ---------- команда ----------
@router.get("/members")
async def members_page(request: Request, q: str = "", page: int = 1, ctx: AuthContext = Depends(current),
                       session: AsyncSession = Depends(get_session)):
    size = get_settings().page_size
    page = max(page, 1)
    scope = policy.visible_department_scope(ctx.actor)
    only_me = None if ctx.actor.is_owner or scope else ctx.actor.user_id  # без відділу бачить лише себе
    people, total = await members.list_members(
        session, ctx.actor.org_id, department_id=scope, only_user_id=only_me, q=q,
        limit=size, offset=(page - 1) * size)
    manage = policy.can_manage_members(ctx.actor)
    depts = [r[0] for r in await departments.list_departments(session, ctx.actor.org_id)] if manage else []
    return render(request, "members.html", ctx, people=people, total=total, q=q, page=page,
                  pages=max((total + size - 1) // size, 1), manage=manage, depts=depts,
                  next_url=f"/members?q={quote(q)}&page={page}")


@router.post("/members")
async def create_member(first_name: str = Form(...), last_name: str = Form(...), telegram_username: str = Form(""),
                        telegram_id: str = Form(""), birth_date: str = Form(""), group_name: str = Form(""), department_id: str = Form(""),
                        ctx: AuthContext = Depends(current), session: AsyncSession = Depends(get_session)):
    _require(policy.can_manage_members(ctx.actor))
    try:
        try:
            data = {"first_name": first_name.strip(), "last_name": last_name.strip(),
                    "telegram_username": normalize_username(telegram_username),
                    "birth_date": parse_date(birth_date), "group_name": group_name.strip() or None,
                    "telegram_id": _parse_telegram_id(telegram_id)}
        except ValueError:
            raise DomainError("invalid_input")
        # порожні поля не передаємо, щоб збіг із наявним учасником не стер його дані
        data = {k: v for k, v in data.items() if v is not None}
        dept = parse_uuid(department_id)
        if dept:
            data["department_id"] = dept
        await members.upsert_member(session, ctx.actor.org_id, data, audit_actor(ctx), source="web")
        await session.commit()
    except DomainError as e:
        return redirect("/members", err=e.code)
    return redirect("/members", msg="member_created")


@router.post("/members/{user_id}/transfer")
async def transfer_member(user_id: uuid.UUID, department_id: str = Form(""), next: str = Form("/members"),
                          ctx: AuthContext = Depends(current), session: AsyncSession = Depends(get_session)):
    _require(policy.can_manage_members(ctx.actor))
    target = _safe_next(next)
    try:
        await members.set_department(session, ctx.actor.org_id, user_id, parse_uuid(department_id), audit_actor(ctx))
        await session.commit()
    except DomainError as e:
        return redirect(target, err=e.code)
    return redirect(target, msg="member_moved")


@router.post("/members/{user_id}/telegram")
async def set_member_telegram(user_id: uuid.UUID, telegram_id: str = Form(""), telegram_username: str = Form(""),
                              next: str = Form("/members"), ctx: AuthContext = Depends(current),
                              session: AsyncSession = Depends(get_session)):
    """Ручна прив'язка Telegram ID без верифікації. Порожній ID скасовує прив'язку."""
    _require(policy.can_manage_members(ctx.actor))
    target = _safe_next(next)
    try:
        try:
            tg_id = _parse_telegram_id(telegram_id)
            uname = normalize_username(telegram_username)
        except ValueError:
            raise DomainError("invalid_input")
        await members.force_telegram(session, ctx.actor.org_id, user_id, tg_id, uname, audit_actor(ctx))
        await session.commit()
    except DomainError as e:
        return redirect(target, err=e.code)
    return redirect(target, msg="telegram_saved" if tg_id is not None else "telegram_unlinked")


# ---------- налаштування та API-ключі ----------
async def _settings_extras(session: AsyncSession, ctx: AuthContext) -> dict:
    org = (await session.execute(select(Organization).where(Organization.id == ctx.actor.org_id))).scalar_one()
    return {
        "api_keys": await keys.list_api_keys(session, ctx.actor.org_id) if policy.can_manage_api_keys(ctx.actor) else [],
        "view": await members.get_member_view(session, ctx.actor.org_id, ctx.actor.user_id),
        "valid_scopes": keys.VALID_SCOPES, "can_keys": policy.can_manage_api_keys(ctx.actor),
        "bot_enabled": await notif.get_bot_enabled(session, ctx.actor.org_id, ctx.actor.user_id),
        "birthday_cfg": parse_birthday_settings((org.settings or {}).get("birthdays")),
        "rem_org": reminder_config.org_form_view(org.settings) if ctx.actor.is_owner else None,
    }


@router.get("/settings")
async def settings_page(request: Request, ctx: AuthContext = Depends(current),
                        session: AsyncSession = Depends(get_session)):
    return render(request, "settings.html", ctx, new_key=None, **await _settings_extras(session, ctx))


@router.post("/settings/notifications")
async def save_notification_settings(bot_enabled: str = Form(""), ctx: AuthContext = Depends(current),
                                     session: AsyncSession = Depends(get_session)):
    await notif.set_bot_enabled(session, ctx.actor.org_id, ctx.actor.user_id, bool(bot_enabled))
    await session.commit()
    return redirect("/settings", msg="settings_saved")


@router.post("/settings/birthdays")
async def save_birthday_settings(enabled: str = Form(""), hour: str = Form("7"), days_before: str = Form("0"),
                                 ctx: AuthContext = Depends(current), session: AsyncSession = Depends(get_session)):
    _require(policy.can_manage_integrations(ctx.actor))
    org = (await session.execute(select(Organization).where(Organization.id == ctx.actor.org_id))).scalar_one()
    cfg = parse_birthday_settings({"enabled": bool(enabled), "hour": hour, "days_before": days_before})
    settings = {**(org.settings or {}), "birthdays": cfg}
    settings.pop("birthdays_last_run", None)  # щоб нові налаштування застосувалися одразу (дублів не буде)
    org.settings = settings
    audit_service.record(session, org.id, "organization.settings_updated", "organization", org.id, audit_actor(ctx), {"birthdays": cfg})
    await session.commit()
    return redirect("/settings", msg="settings_saved")


@router.post("/settings/api-keys")
async def create_api_key(request: Request, name: str = Form(...), scopes: list[str] = Form(default=[]),
                         ctx: AuthContext = Depends(current), session: AsyncSession = Depends(get_session)):
    _require(policy.can_manage_api_keys(ctx.actor))
    try:
        key, full = await keys.create_api_key(session, ctx.actor.org_id, name, scopes, audit_actor(ctx))
        await session.commit()
    except DomainError as e:
        return redirect("/settings", err=e.code)
    resp = render(request, "settings.html", ctx, new_key=full, **await _settings_extras(session, ctx))
    resp.headers["Cache-Control"] = "no-store"  # ключ показується один раз
    return resp


@router.post("/settings/api-keys/{key_id}/revoke")
async def revoke_api_key(key_id: uuid.UUID, ctx: AuthContext = Depends(current),
                         session: AsyncSession = Depends(get_session)):
    _require(policy.can_manage_api_keys(ctx.actor))
    try:
        await keys.revoke_api_key(session, ctx.actor.org_id, key_id, audit_actor(ctx))
        await session.commit()
    except DomainError as e:
        return redirect("/settings", err=e.code)
    return redirect("/settings", msg="key_revoked")


# ---------- дрібні прогалини адміністрування ----------
_account_limiter = RateLimiter(limit=5, window_seconds=300)  # спроби зміни пароля на людину; для кількох процесів потрібен Redis


@router.post("/departments/{dept_id}/edit")
async def edit_department(dept_id: uuid.UUID, name: str = Form(""), description: str = Form(""),
                          ctx: AuthContext = Depends(current), session: AsyncSession = Depends(get_session)):
    _require(policy.can_create_department(ctx.actor))
    try:
        await departments.update_department(session, ctx.actor.org_id, dept_id, name, description, audit_actor(ctx))
        await session.commit()
    except DomainError as e:
        await session.rollback()
        return redirect(f"/departments/{dept_id}", err=e.code)
    return redirect(f"/departments/{dept_id}", msg="department_updated")


@router.post("/members/{user_id}/edit")
async def edit_member(user_id: uuid.UUID, first_name: str = Form(""), last_name: str = Form(""), group_name: str = Form(""),
                      birth_date: str = Form(""), next: str = Form("/members"), ctx: AuthContext = Depends(current),
                      session: AsyncSession = Depends(get_session)):
    _require(policy.can_manage_members(ctx.actor))
    target = _safe_next(next)
    try:
        try:
            data = {"first_name": first_name.strip(), "last_name": last_name.strip(),
                    "group_name": group_name.strip() or None, "birth_date": parse_date(birth_date)}
        except ValueError:
            raise DomainError("invalid_input")
        await members.patch_member(session, ctx.actor.org_id, user_id, data, audit_actor(ctx))
        await session.commit()
    except DomainError as e:
        await session.rollback()
        return redirect(target, err=e.code)
    return redirect(target, msg="member_updated")


@router.post("/members/{user_id}/deactivate")
async def deactivate_member(user_id: uuid.UUID, next: str = Form("/members"), ctx: AuthContext = Depends(current),
                            session: AsyncSession = Depends(get_session)):
    _require(policy.can_manage_members(ctx.actor))
    target = _safe_next(next)
    try:
        await members.deactivate_member(session, ctx.actor.org_id, user_id, audit_actor(ctx))
        await session.commit()
    except DomainError as e:
        await session.rollback()
        return redirect(target, err=e.code)
    return redirect(target, msg="member_deactivated")


@router.post("/settings/account")
async def update_account(current_password: str = Form(""), new_password: str = Form(""), email: str = Form(""),
                         ctx: AuthContext = Depends(current), session: AsyncSession = Depends(get_session)):
    _require(ctx.actor.is_owner)
    try:
        if not _account_limiter.allow(str(ctx.actor.user_id)):
            raise DomainError("too_many_requests", 429)
        await auth_service.update_owner_account(session, ctx.actor.org_id, ctx.actor.user_id, current_password,
                                                new_password, email, ctx.session_id)
        await session.commit()
    except DomainError as e:
        await session.rollback()
        return redirect("/settings", err=e.code)
    return redirect("/settings", msg="account_saved")


# >>> reminders-flex:route
@router.post("/settings/reminders")
async def save_reminders(preset: str = Form(""), kind: list[str] = Form(default=[]), offset: list[str] = Form(default=[]),
                         offset_unit: list[str] = Form(default=[]), count: list[str] = Form(default=[]),
                         every: list[str] = Form(default=[]), every_unit: list[str] = Form(default=[]),
                         to: list[str] = Form(default=[]), ctx: AuthContext = Depends(current),
                         session: AsyncSession = Depends(get_session)):
    """Нагадування за замовчуванням для всієї організації (лише Голова)."""
    _require(ctx.actor.is_owner)
    try:
        rules = rem.preset_rules(preset) if preset else rem.rows_to_rules(kind, offset, offset_unit, count, every, every_unit, to)
        await reminder_config.set_org_rules(session, ctx.actor.org_id, ctx.actor, rules, audit_actor(ctx))
        await session.commit()
    except ValueError:
        await session.rollback()
        return redirect("/settings", err="reminder_invalid")
    except DomainError as e:
        await session.rollback()
        return redirect("/settings", err=e.code)
    return redirect("/settings", msg="reminders_saved")
# <<< reminders-flex:route
