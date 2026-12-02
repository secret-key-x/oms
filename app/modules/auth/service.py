import datetime as dt
import uuid
from dataclasses import dataclass

from sqlalchemy import and_, delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import DomainError
from app.core.security import (
    format_code, new_code, new_token, normalize_code, sha256_hex, verify_password,
)
from app.models import DepartmentMembership, OneTimeCode, Organization, TelegramAccount, User, WebSession
from app.modules.notifications import service as notifications_service
from app.modules.permissions.policy import Actor

TOUCH_EVERY = dt.timedelta(minutes=5)


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


@dataclass(frozen=True)
class AuthContext:
    actor: Actor
    user: User
    csrf_token: str
    session_id: uuid.UUID
    tz: str = "Europe/Kyiv"
    unread: int = 0


async def issue_one_time_code(
    session: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID, purpose: str, ttl: dt.timedelta
) -> tuple[str, dt.datetime]:
    now = _now()
    # попередні невикористані коди цієї людини й цього призначення втрачають чинність
    await session.execute(update(OneTimeCode).where(
        OneTimeCode.organization_id == org_id, OneTimeCode.user_id == user_id,
        OneTimeCode.purpose == purpose, OneTimeCode.used_at.is_(None)).values(used_at=now))
    code = new_code()
    expires = now + ttl
    session.add(OneTimeCode(organization_id=org_id, user_id=user_id, purpose=purpose,
                            code_hash=sha256_hex(code), expires_at=expires))
    await session.flush()
    return format_code(code), expires


async def consume_code(session: AsyncSession, purpose: str, raw: str, org_id: uuid.UUID | None = None) -> OneTimeCode:
    stmt = select(OneTimeCode).where(
        OneTimeCode.code_hash == sha256_hex(normalize_code(raw)), OneTimeCode.purpose == purpose,
        OneTimeCode.used_at.is_(None), OneTimeCode.expires_at > _now(),
    ).with_for_update()
    if org_id is not None:
        stmt = stmt.where(OneTimeCode.organization_id == org_id)
    row = (await session.execute(stmt)).scalar_one_or_none()
    if row is None:
        raise DomainError("code_invalid", 400)
    row.used_at = _now()
    return row


async def create_session(session: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID, ttl_hours: int) -> tuple[str, WebSession]:
    token = new_token()
    ws = WebSession(organization_id=org_id, user_id=user_id, token_hash=sha256_hex(token),
                    csrf_token=new_token(), expires_at=_now() + dt.timedelta(hours=ttl_hours))
    session.add(ws)
    await session.flush()
    return token, ws


async def _active_user(session, org_id, user_id) -> User | None:
    return (await session.execute(select(User).where(
        User.organization_id == org_id, User.id == user_id, User.is_active.is_(True)))).scalar_one_or_none()


async def login_with_code(session: AsyncSession, raw: str, ttl_hours: int) -> tuple[str, WebSession]:
    row = await consume_code(session, "login", raw)
    user = await _active_user(session, row.organization_id, row.user_id)
    if user is None:
        raise DomainError("code_invalid", 400)
    return await create_session(session, user.organization_id, user.id, ttl_hours)


async def login_with_password(session: AsyncSession, email: str, password: str, ttl_hours: int) -> tuple[str, WebSession]:
    owners = (await session.execute(select(User).where(
        User.email == email.strip().lower(), User.org_role == "owner", User.is_active.is_(True),
        User.password_hash.is_not(None)).order_by(User.created_at))).scalars().all()
    matched = None
    for u in owners:
        if verify_password(u.password_hash, password):
            matched = u
            break
    if not owners:
        verify_password(None, password)  # вирівнюємо час відповіді
    if matched is None:
        raise DomainError("credentials_invalid", 401)
    return await create_session(session, matched.organization_id, matched.id, ttl_hours)


async def login_with_telegram_id(session: AsyncSession, telegram_id: int, ttl_hours: int) -> tuple[str, WebSession]:
    rows = (await session.execute(
        select(TelegramAccount, User).join(User, and_(
            User.organization_id == TelegramAccount.organization_id, User.id == TelegramAccount.user_id))
        .where(TelegramAccount.telegram_id == telegram_id, TelegramAccount.status == "confirmed",
               User.is_active.is_(True)))).all()
    if not rows:
        raise DomainError("member_not_linked", 403)
    if len(rows) > 1:
        raise DomainError("unknown", 409)  # кілька організацій: потрібне зіставлення бота з організацією (пізніше)
    return await create_session(session, rows[0][1].organization_id, rows[0][1].id, ttl_hours)


async def get_context(session: AsyncSession, token: str) -> AuthContext | None:
    now = _now()
    row = (await session.execute(
        select(WebSession, User).join(User, and_(
            User.organization_id == WebSession.organization_id, User.id == WebSession.user_id))
        .where(WebSession.token_hash == sha256_hex(token), WebSession.expires_at > now,
               User.is_active.is_(True)))).first()
    if row is None:
        return None
    ws, user = row
    mem = (await session.execute(select(DepartmentMembership).where(
        DepartmentMembership.organization_id == user.organization_id,
        DepartmentMembership.user_id == user.id))).scalar_one_or_none()
    if now - ws.last_seen_at > TOUCH_EVERY:
        ws.last_seen_at = now
        await session.commit()
    actor = Actor(user_id=user.id, org_id=user.organization_id, is_owner=user.org_role == "owner",
                  department_id=mem.department_id if mem else None, is_dept_head=bool(mem and mem.is_head))
    tz = (await session.execute(select(Organization.timezone).where(Organization.id == user.organization_id))).scalar_one()
    unread = await notifications_service.unread_count(session, user.organization_id, user.id)
    return AuthContext(actor=actor, user=user, csrf_token=ws.csrf_token, session_id=ws.id, tz=tz, unread=unread)


async def delete_session(session: AsyncSession, token: str) -> None:
    await session.execute(delete(WebSession).where(WebSession.token_hash == sha256_hex(token)))


async def update_owner_account(
    session: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID, current_password: str, new_password: str,
    new_email: str, keep_session_id: uuid.UUID,
) -> list[str]:
    """Зміна пошти та/або пароля Голови. Потрібен чинний пароль. Після зміни пароля інші сесії завершуються."""
    import re

    from app.core.security import hash_password
    from app.modules.audit import service as audit
    from app.modules.audit.service import AuditActor

    user = await _active_user(session, org_id, user_id)
    if user is None or user.org_role != "owner":
        raise DomainError("forbidden", 403)
    if not verify_password(user.password_hash, current_password or ""):
        raise DomainError("credentials_invalid", 401)
    changed: list[str] = []
    email = (new_email or "").strip().lower()
    if email and email != (user.email or ""):
        if len(email) > 254 or not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
            raise DomainError("invalid_input")
        clash = (await session.execute(select(User.id).where(
            User.organization_id == org_id, User.email == email, User.id != user.id))).first()
        if clash:
            raise DomainError("email_taken", 409)
        user.email = email
        changed.append("email")
    if new_password:
        if len(new_password) < 12 or len(new_password) > 256:
            raise DomainError("password_weak")
        user.password_hash = hash_password(new_password)
        changed.append("password")
    if not changed:
        raise DomainError("invalid_input")
    await session.flush()
    if "password" in changed:
        await session.execute(delete(WebSession).where(
            WebSession.organization_id == org_id, WebSession.user_id == user_id, WebSession.id != keep_session_id))
    audit.record(session, org_id, "user.account_updated", "user", user.id, AuditActor(user_id=user.id), {"fields": changed})
    return changed
