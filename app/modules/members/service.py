import datetime as dt
import uuid

from sqlalchemy import and_, delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import DomainError
from app.models import Department, DepartmentMembership, TelegramAccount, User, WebSession
from app.models.base import utcnow
from app.modules.audit import service as audit
from app.modules.audit.service import AuditActor
from app.modules.departments.service import get_department
from app.modules.tasks import service as tasks_service

TRACKED = ("first_name", "last_name", "birth_date", "group_name", "external_id")


def _base_query(org_id: uuid.UUID):
    return (
        select(User, TelegramAccount, DepartmentMembership, Department)
        .outerjoin(TelegramAccount, and_(
            TelegramAccount.organization_id == User.organization_id, TelegramAccount.user_id == User.id))
        .outerjoin(DepartmentMembership, and_(
            DepartmentMembership.organization_id == User.organization_id,
            DepartmentMembership.user_id == User.id))
        .outerjoin(Department, and_(
            Department.organization_id == DepartmentMembership.organization_id,
            Department.id == DepartmentMembership.department_id))
        .where(User.organization_id == org_id)
    )


def to_view(user: User, acc: TelegramAccount | None, mem: DepartmentMembership | None, dept: Department | None) -> dict:
    return {
        "id": user.id, "external_id": user.external_id,
        "first_name": user.first_name, "last_name": user.last_name, "org_role": user.org_role,
        "telegram_id": acc.telegram_id if acc else None,
        "telegram_username": acc.username if acc else None,
        "telegram_status": acc.status if acc else "unlinked",
        "birth_date": user.birth_date, "group_name": user.group_name,
        "department_id": dept.id if dept else None, "department_name": dept.name if dept else None,
        "is_head": bool(mem.is_head) if mem else False,
        "is_active": user.is_active, "updated_at": user.updated_at,
    }


async def get_member_view(session: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID) -> dict:
    row = (await session.execute(_base_query(org_id).where(User.id == user_id))).first()
    if row is None:
        raise DomainError("member_not_found", 404)
    return to_view(*row)


def _like(term: str) -> str:
    return "%" + term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


async def list_members(
    session: AsyncSession, org_id: uuid.UUID, *, department_id: uuid.UUID | None = None,
    only_user_id: uuid.UUID | None = None, q: str | None = None,
    updated_since: dt.datetime | None = None, include_inactive: bool = False,
    limit: int = 25, offset: int = 0, order_by_update: bool = False,
) -> tuple[list[dict], int]:
    stmt = _base_query(org_id)
    if not include_inactive:
        stmt = stmt.where(User.is_active.is_(True))
    if department_id is not None:
        stmt = stmt.where(DepartmentMembership.department_id == department_id)
    if only_user_id is not None:
        stmt = stmt.where(User.id == only_user_id)
    if updated_since is not None:
        stmt = stmt.where(User.updated_at >= updated_since)
    for term in (q or "").split()[:5]:
        pat = _like(term.lstrip("@").lower())
        stmt = stmt.where(or_(
            func.lower(User.first_name).like(pat, escape="\\"),
            func.lower(User.last_name).like(pat, escape="\\"),
            func.lower(func.coalesce(User.group_name, "")).like(pat, escape="\\"),
            func.coalesce(TelegramAccount.username, "").like(pat, escape="\\"),
        ))
    ids = stmt.with_only_columns(User.id).order_by(None).subquery()
    total = (await session.execute(select(func.count()).select_from(ids))).scalar_one()
    order = (User.updated_at, User.id) if order_by_update else (User.last_name, User.first_name, User.id)
    rows = (await session.execute(stmt.order_by(*order).limit(limit).offset(offset))).all()
    return [to_view(*r) for r in rows], total


async def _get_user(session: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID) -> User:
    u = (await session.execute(select(User).where(User.organization_id == org_id, User.id == user_id))).scalar_one_or_none()
    if u is None:
        raise DomainError("member_not_found", 404)
    return u


async def _account_for_user(session, org_id, user_id) -> TelegramAccount | None:
    return (await session.execute(select(TelegramAccount).where(
        TelegramAccount.organization_id == org_id, TelegramAccount.user_id == user_id))).scalar_one_or_none()


async def find_existing(session: AsyncSession, org_id: uuid.UUID, data: dict) -> User | None:
    """Пошук за telegram_id, потім external_id (сильні ключі). За username лише якщо сильних збігів немає."""
    strong: set[uuid.UUID] = set()
    if data.get("telegram_id") is not None:
        uid = (await session.execute(select(TelegramAccount.user_id).where(
            TelegramAccount.organization_id == org_id, TelegramAccount.telegram_id == data["telegram_id"]))).scalar_one_or_none()
        if uid:
            strong.add(uid)
    if data.get("external_id"):
        uid = (await session.execute(select(User.id).where(
            User.organization_id == org_id, User.external_id == data["external_id"]))).scalar_one_or_none()
        if uid:
            strong.add(uid)
    if len(strong) > 1:
        raise DomainError("member_conflict", 409)
    if strong:
        return await _get_user(session, org_id, next(iter(strong)))
    uname = data.get("telegram_username")
    if uname:
        ids = (await session.execute(select(TelegramAccount.user_id).where(
            TelegramAccount.organization_id == org_id, TelegramAccount.username == uname))).scalars().all()
        if len(ids) > 1:
            raise DomainError("username_ambiguous", 409)
        if ids:
            return await _get_user(session, org_id, ids[0])
    return None


async def apply_telegram(session, org_id, user: User, data: dict, source: str, changes: dict) -> None:
    has_id = data.get("telegram_id") is not None
    has_uname = "telegram_username" in data
    if not has_id and not has_uname:
        return
    acc = await _account_for_user(session, org_id, user.id)
    if acc is None:
        if not has_id and data.get("telegram_username") is None:
            return
        acc = TelegramAccount(organization_id=org_id, user_id=user.id, status="unlinked", source=source)
        session.add(acc)
        changes["telegram"] = "created"
    if has_id:
        tg_id = data["telegram_id"]
        clash = (await session.execute(select(TelegramAccount.id).where(
            TelegramAccount.organization_id == org_id, TelegramAccount.telegram_id == tg_id,
            TelegramAccount.user_id != user.id))).first()
        if clash:
            raise DomainError("telegram_id_taken", 409)
        if acc.telegram_id != tg_id or acc.status != "confirmed":
            changes["telegram_id"] = (acc.telegram_id, tg_id)
            acc.telegram_id, acc.status, acc.source, acc.linked_at = tg_id, "confirmed", source, utcnow()
    if has_uname and acc.username != data["telegram_username"]:
        changes["telegram_username"] = (acc.username, data["telegram_username"])
        acc.username = data["telegram_username"]


async def set_department(
    session: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID, dept_id: uuid.UUID | None, actor: AuditActor
) -> bool:
    await _get_user(session, org_id, user_id)
    mem = (await session.execute(select(DepartmentMembership).where(
        DepartmentMembership.organization_id == org_id, DepartmentMembership.user_id == user_id))).scalar_one_or_none()
    if dept_id is None:
        if mem is None:
            return False
        await session.delete(mem)
        audit.record(session, org_id, "member.department_removed", "user", user_id, actor,
                     {"from": mem.department_id})
        await session.flush()
        return True
    await get_department(session, org_id, dept_id)
    if mem is None:
        session.add(DepartmentMembership(organization_id=org_id, user_id=user_id, department_id=dept_id, is_head=False))
        audit.record(session, org_id, "member.department_set", "user", user_id, actor, {"to": dept_id})
    elif mem.department_id != dept_id:
        old = mem.department_id
        mem.department_id, mem.is_head = dept_id, False  # перехід у інший відділ знімає роль голови
        audit.record(session, org_id, "member.department_moved", "user", user_id, actor, {"from": old, "to": dept_id})
    else:
        return False
    await session.flush()
    return True


async def _apply_changes(session, org_id, user: User, data: dict, actor: AuditActor, source: str, created: bool) -> dict:
    changes: dict = {}
    for f in TRACKED:
        if f not in data:
            continue
        new = data[f]
        if f in ("first_name", "last_name") and not new:
            raise DomainError("name_required")
        if f == "external_id" and new:
            clash = (await session.execute(select(User.id).where(
                User.organization_id == org_id, User.external_id == new, User.id != user.id))).first()
            if clash:
                raise DomainError("external_id_taken", 409)
        if getattr(user, f) != new:
            changes[f] = (getattr(user, f), new)
            setattr(user, f, new)
    await session.flush()
    await apply_telegram(session, org_id, user, data, source, changes)
    if "department_id" in data and await set_department(session, org_id, user.id, data["department_id"], actor):
        changes["department_id"] = data["department_id"]
    if changes and not created:
        user.updated_at = utcnow()
    await session.flush()
    return changes


async def upsert_member(
    session: AsyncSession, org_id: uuid.UUID, data: dict, actor: AuditActor, source: str = "integration_api"
) -> tuple[User, bool]:
    """Відсутні поля не змінюються, явний null очищає поле (крім імені та прізвища)."""
    user = await find_existing(session, org_id, data)
    created = user is None
    if created:
        if not data.get("first_name") or not data.get("last_name"):
            raise DomainError("name_required")
        user = User(organization_id=org_id, first_name=data["first_name"], last_name=data["last_name"], org_role="member")
        session.add(user)
        await session.flush()
    elif not user.is_active:
        user.is_active = True
        audit.record(session, org_id, "member.reactivated", "user", user.id, actor)
    changes = await _apply_changes(session, org_id, user, data, actor, source, created)
    if created or changes:
        audit.record(session, org_id, "member.created" if created else "member.updated", "user", user.id, actor, changes)
    return user, created


async def patch_member(session: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID, data: dict, actor: AuditActor) -> User:
    user = await _get_user(session, org_id, user_id)
    if not user.is_active:
        raise DomainError("member_not_found", 404)
    changes = await _apply_changes(session, org_id, user, data, actor, "integration_api", False)
    if changes:
        audit.record(session, org_id, "member.updated", "user", user.id, actor, changes)
    return user


async def deactivate_member(session: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID, actor: AuditActor) -> None:
    user = await _get_user(session, org_id, user_id)
    if user.org_role == "owner":
        raise DomainError("cannot_deactivate_owner", 409)
    if not user.is_active:
        return
    user.is_active = False
    user.updated_at = utcnow()
    await tasks_service.release_user(session, org_id, user_id, actor)
    await session.execute(delete(WebSession).where(WebSession.organization_id == org_id, WebSession.user_id == user_id))
    await session.execute(delete(DepartmentMembership).where(
        DepartmentMembership.organization_id == org_id, DepartmentMembership.user_id == user_id))
    audit.record(session, org_id, "member.deactivated", "user", user_id, actor)
    await session.flush()


async def users_without_department(session: AsyncSession, org_id: uuid.UUID) -> list[User]:
    sub = select(DepartmentMembership.user_id).where(DepartmentMembership.organization_id == org_id)
    return list((await session.execute(
        select(User).where(User.organization_id == org_id, User.is_active.is_(True), User.id.not_in(sub))
        .order_by(User.last_name, User.first_name))).scalars())


async def force_telegram(
    session: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID, telegram_id: int | None,
    username: str | None, actor: AuditActor, source: str = "web",
) -> None:
    """Ручна прив'язка без верифікації з боку людини (лише для Голови організації).
    telegram_id=None скасовує прив'язку. username=None залишає username без змін."""
    user = await _get_user(session, org_id, user_id)
    if not user.is_active:
        raise DomainError("member_not_found", 404)
    changes: dict = {}
    data: dict = {}
    if telegram_id is not None:
        data["telegram_id"] = telegram_id
    if username is not None:
        data["telegram_username"] = username
    if telegram_id is None:
        acc = await _account_for_user(session, org_id, user_id)
        if acc is not None and (acc.telegram_id is not None or acc.status == "confirmed"):
            changes["telegram_id"] = (acc.telegram_id, None)
            acc.telegram_id, acc.status, acc.linked_at = None, "unlinked", None
    await apply_telegram(session, org_id, user, data, source, changes)
    if changes:
        user.updated_at = utcnow()
        action = "member.telegram_forced" if telegram_id is not None else "member.telegram_unlinked"
        audit.record(session, org_id, action, "user", user_id, actor, changes)
    await session.flush()
