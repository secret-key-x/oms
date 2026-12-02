"""Опитування часу (when2meet): створення, відповіді (зі входом для команди, за посиланням для публічних), підсумок."""
import hmac
import secrets
import uuid
from zoneinfo import ZoneInfo

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import DomainError
from app.core.security import sha256_hex
from app.models import Department, DepartmentMembership, Meeting, MeetingResponse, User
from app.models.base import utcnow
from app.modules.audit import service as audit
from app.modules.audit.service import AuditActor
from app.modules.meetings import rules, view
from app.modules.notifications import events
from app.modules.notifications import service as notif
from app.modules.permissions import policy
from app.modules.permissions.policy import Actor, MeetingAccess

MAX_OPEN_PUBLIC = 50


def grid_of(m: Meeting) -> rules.Grid:
    return rules.Grid(tuple(m.dates), m.start_minute, m.end_minute, m.step_minutes)


def _access(m: Meeting) -> MeetingAccess:
    return MeetingAccess(created_by=m.created_by, kind=m.kind, department_id=m.department_id)


def public_url(m: Meeting) -> str | None:
    return notif.absolute_url(f"/m/{m.token}") if m.kind == "public" and m.token else None


# ---------------- доступ ----------------
async def get_meeting(session: AsyncSession, org_id: uuid.UUID, meeting_id: uuid.UUID) -> Meeting:
    m = (await session.execute(select(Meeting).where(Meeting.organization_id == org_id, Meeting.id == meeting_id))).scalar_one_or_none()
    if m is None:
        raise DomainError("meeting_not_found", 404)
    return m


async def require_view(session, org_id, actor: Actor, meeting_id) -> Meeting:
    m = await get_meeting(session, org_id, meeting_id)
    if not policy.can_view_meeting(actor, _access(m)):
        raise DomainError("meeting_not_found", 404)  # чуже опитування не розкриває своєї наявності
    return m


async def require_manage(session, org_id, actor: Actor, meeting_id) -> Meeting:
    m = await require_view(session, org_id, actor, meeting_id)
    if not policy.can_manage_meeting(actor, _access(m)):
        raise DomainError("forbidden", 403)
    return m


async def public_by_token(session: AsyncSession, token: str) -> Meeting:
    m = None
    if token and len(token) <= 64:
        m = (await session.execute(select(Meeting).where(Meeting.token == token, Meeting.kind == "public"))).scalar_one_or_none()
    if m is None:
        raise DomainError("meeting_not_found", 404)
    return m


async def _responses(session: AsyncSession, m: Meeting) -> list[MeetingResponse]:
    return list((await session.execute(select(MeetingResponse).where(
        MeetingResponse.organization_id == m.organization_id, MeetingResponse.meeting_id == m.id)
        .order_by(MeetingResponse.created_at, MeetingResponse.id))).scalars())


def _final_text(m: Meeting) -> str | None:
    if m.final_start is None or not m.final_slots:
        return None
    return rules.describe_window(grid_of(m), m.final_start, m.final_slots)


# ---------------- створення ----------------
async def create_meeting(
    session: AsyncSession, org_id: uuid.UUID, actor: Actor, tz: str, *, title: str, description: str | None, kind: str,
    dates: list, start_hour: int, end_hour: int, step: int, department_id: uuid.UUID | None, show_results: bool,
    audit_actor: AuditActor,
) -> Meeting:
    if not policy.can_create_meeting(actor):
        raise DomainError("forbidden", 403)
    title = " ".join((title or "").split())
    description = (description or "").strip() or None
    if not title or len(title) > 200 or (description and len(description) > 2000) or kind not in ("team", "public"):
        raise DomainError("invalid_input")
    if not (0 <= start_hour <= 23 and 1 <= end_hour <= 24 and end_hour > start_hour) or step not in rules.STEPS:
        raise DomainError("invalid_input", 400, "Некоректний діапазон годин або крок")
    today = utcnow().astimezone(ZoneInfo(tz)).date()
    try:
        days = rules.parse_dates(dates, today)
    except ValueError as e:
        raise DomainError("invalid_input", 400, str(e))
    if kind == "public":
        department_id = None
        open_public = (await session.execute(select(func.count()).select_from(Meeting).where(
            Meeting.organization_id == org_id, Meeting.kind == "public", Meeting.status == "open"))).scalar_one()
        if open_public >= MAX_OPEN_PUBLIC:
            raise DomainError("too_many_meetings", 409)
    elif not actor.is_owner:
        department_id = actor.department_id  # голова відділу запрошує лише свій відділ
        if department_id is None:
            raise DomainError("forbidden", 403)
    elif department_id is not None and not (await session.execute(select(Department.id).where(
            Department.organization_id == org_id, Department.id == department_id))).first():
        raise DomainError("department_not_found", 404)
    m = Meeting(organization_id=org_id, created_by=actor.user_id, kind=kind, title=title, description=description, dates=days,
                start_minute=start_hour * 60, end_minute=end_hour * 60, step_minutes=step, timezone=tz,
                department_id=department_id, token=secrets.token_urlsafe(16) if kind == "public" else None,
                show_results=show_results, status="open")
    session.add(m)
    await session.flush()
    audit.record(session, org_id, "meeting.created", "meeting", m.id, audit_actor, {"title": title, "kind": kind})
    if kind == "team":
        stmt = select(User.id).where(User.organization_id == org_id, User.is_active.is_(True), User.id != actor.user_id)
        if department_id is not None:
            stmt = stmt.join(DepartmentMembership, and_(
                DepartmentMembership.organization_id == User.organization_id, DepartmentMembership.user_id == User.id)
            ).where(DepartmentMembership.department_id == department_id)
        recipients = set((await session.execute(stmt)).scalars())
        who = (await session.execute(select(User.first_name, User.last_name).where(
            User.organization_id == org_id, User.id == actor.user_id))).one()
        t, text = events.render_message("meeting.created", title=title, actor=f"{who[1]} {who[0]}")
        link = f"/meetings/{m.id}"
        await notif.emit(session, org_id, "meeting.created", recipients, title=t, text=text, link=link,
                         data={"meeting": {"id": str(m.id), "title": title, "url": notif.absolute_url(link)}})
    return m


# ---------------- списки й сторінки ----------------
async def list_meetings(session: AsyncSession, org_id: uuid.UUID, actor: Actor) -> list[dict]:
    n_sq = (select(MeetingResponse.meeting_id, func.count().label("n")).where(MeetingResponse.organization_id == org_id)
            .group_by(MeetingResponse.meeting_id).subquery())
    stmt = (select(Meeting, func.coalesce(n_sq.c.n, 0)).outerjoin(n_sq, n_sq.c.meeting_id == Meeting.id)
            .where(Meeting.organization_id == org_id))
    if not actor.is_owner:
        audience = [Meeting.department_id.is_(None)]
        if actor.department_id is not None:
            audience.append(Meeting.department_id == actor.department_id)
        stmt = stmt.where(or_(Meeting.created_by == actor.user_id, and_(Meeting.kind == "team", or_(*audience))))
    order = case((Meeting.status == "open", 0), else_=1)
    rows = (await session.execute(stmt.order_by(order, Meeting.created_at.desc()).limit(200))).all()
    return [{"meeting": m, "n": n, "can_manage": policy.can_manage_meeting(actor, _access(m)),
             "range": f"{m.dates[0].strftime('%d.%m.%Y')} – {m.dates[-1].strftime('%d.%m.%Y')}" if len(m.dates) > 1 else m.dates[0].strftime("%d.%m.%Y")}
            for m, n in rows]


async def detail(session: AsyncSession, org_id: uuid.UUID, actor: Actor, meeting_id: uuid.UUID) -> dict:
    m = await require_view(session, org_id, actor, meeting_id)
    acc = _access(m)
    manage = policy.can_manage_meeting(actor, acc)
    respond = policy.can_respond_meeting(actor, acc) and m.status == "open"
    rows = await _responses(session, m)
    mine = next((r for r in rows if r.user_id == actor.user_id), None) if m.kind == "team" else None
    see = m.show_results or manage
    v = view.build(grid_of(m), [(r.name, frozenset(r.slots)) for r in rows], frozenset(mine.slots) if mine else frozenset(), see)
    author = (await session.execute(select(User.first_name, User.last_name).where(
        User.organization_id == org_id, User.id == m.created_by))).first()
    dept = None
    if m.department_id:
        dept = (await session.execute(select(Department.name).where(
            Department.organization_id == org_id, Department.id == m.department_id))).scalar_one_or_none()
    return {"meeting": m, "v": v, "can_manage": manage, "can_respond": respond, "my_answered": mine is not None,
            "public_url": public_url(m) if manage else None, "final_text": _final_text(m),
            "author": f"{author[1]} {author[0]}" if author else "—", "audience": dept or "Уся організація", "n": len(rows)}


# ---------------- відповіді ----------------
def _validate(m: Meeting, raw) -> list[int]:
    try:
        return rules.validate_selection(grid_of(m), raw)
    except ValueError:
        raise DomainError("slots_invalid")


async def respond_team(session: AsyncSession, org_id: uuid.UUID, actor: Actor, meeting_id: uuid.UUID, raw_slots) -> None:
    m = await require_view(session, org_id, actor, meeting_id)
    if not policy.can_respond_meeting(actor, _access(m)):
        raise DomainError("forbidden", 403)
    if m.status != "open":
        raise DomainError("meeting_closed", 409)
    selected = _validate(m, raw_slots)
    who = (await session.execute(select(User.first_name, User.last_name).where(
        User.organization_id == org_id, User.id == actor.user_id))).one()
    key = f"user:{actor.user_id}"
    row = (await session.execute(select(MeetingResponse).where(
        MeetingResponse.meeting_id == m.id, MeetingResponse.name_key == key))).scalar_one_or_none()
    if row is None:
        try:
            async with session.begin_nested():
                session.add(MeetingResponse(organization_id=org_id, meeting_id=m.id, user_id=actor.user_id,
                                            name=f"{who[1]} {who[0]}"[:120], name_key=key, slots=selected))
        except IntegrityError:  # паралельний запит тієї ж людини
            row = (await session.execute(select(MeetingResponse).where(
                MeetingResponse.meeting_id == m.id, MeetingResponse.name_key == key))).scalar_one()
            row.slots = selected
    else:
        row.slots = selected
    await session.flush()


def _parse_cookie(cookie: str | None):
    try:
        rid, secret = (cookie or "").split(".", 1)
        return uuid.UUID(rid), secret
    except ValueError:
        return None


def _mine_from_cookie(rows: list[MeetingResponse], cookie: str | None) -> MeetingResponse | None:
    parsed = _parse_cookie(cookie)
    if parsed is None:
        return None
    rid, secret = parsed
    for r in rows:
        if r.id == rid and r.secret_hash and hmac.compare_digest(r.secret_hash, sha256_hex(secret)):
            return r
    return None


async def public_detail(session: AsyncSession, m: Meeting, cookie: str | None, override_slots: frozenset | None = None) -> dict:
    rows = await _responses(session, m)
    mine = _mine_from_cookie(rows, cookie)
    mine_slots = override_slots if override_slots is not None else (frozenset(mine.slots) if mine else frozenset())
    v = view.build(grid_of(m), [(r.name, frozenset(r.slots)) for r in rows], mine_slots, m.show_results)
    return {"meeting": m, "v": v, "my_name": mine.name if mine else "", "answered": mine is not None,
            "final_text": _final_text(m), "n": len(rows)}


async def respond_public(session: AsyncSession, m: Meeting, name: str, raw_slots, cookie: str | None, tg_user: dict | None = None):
    """Повертає (відповідь, секрет для cookie або None).
    tg_user: ПІДТВЕРДЖЕНІ дані Telegram (підпис initData перевірено). Тоді ім'я береться з Telegram, а відповідь прив'язана
    до Telegram ID: людина змінює її з будь-якого пристрою без cookie й не потребує вводити ім'я."""
    if m.kind != "public":
        raise DomainError("meeting_not_found", 404)
    if m.status != "open":
        raise DomainError("meeting_closed", 409)
    selected = _validate(m, raw_slots)
    rows = await _responses(session, m)
    secret = None
    if tg_user is not None:
        key, name = f"tg:{int(tg_user['id'])}", rules.telegram_name(tg_user)
        row = next((r for r in rows if r.name_key == key), None)
        if row is not None:
            row.name, row.slots = name, selected
        else:
            if len(rows) >= rules.MAX_RESPONSES:
                raise DomainError("meeting_full", 409)
            row = MeetingResponse(organization_id=m.organization_id, meeting_id=m.id, name=name, name_key=key, slots=selected)
            session.add(row)
    else:
        try:
            name = rules.clean_name(name)
        except ValueError:
            raise DomainError("name_invalid")
        key = rules.name_key(name)
        mine = _mine_from_cookie(rows, cookie)
        # ім'я зайняте, якщо його вже вказали (також як ім'я з Telegram): інакше можна видати себе за іншого
        if any(r.name.casefold() == name.casefold() and (mine is None or r.id != mine.id) for r in rows):
            raise DomainError("name_taken", 409)
        if mine is not None:
            mine.name, mine.name_key, mine.slots = name, key, selected
            row = mine
        else:
            if len(rows) >= rules.MAX_RESPONSES:
                raise DomainError("meeting_full", 409)
            secret = secrets.token_urlsafe(24)
            row = MeetingResponse(organization_id=m.organization_id, meeting_id=m.id, name=name, name_key=key,
                                  secret_hash=sha256_hex(secret), slots=selected)
            session.add(row)
    try:
        async with session.begin_nested():
            await session.flush()
    except IntegrityError:  # те саме ім'я або Telegram ID зайняли паралельно
        raise DomainError("name_taken", 409)
    return row, secret


async def tg_lookup(session: AsyncSession, m: Meeting, tg_user: dict) -> dict:
    """Що показати людині з Telegram: її ім'я та попередню відповідь (якщо вже відповідала)."""
    key = f"tg:{int(tg_user['id'])}"
    row = next((r for r in await _responses(session, m) if r.name_key == key), None)
    return {"name": row.name if row else rules.telegram_name(tg_user), "slots": [int(i) for i in row.slots] if row else [],
            "answered": row is not None}


# ---------------- керування ----------------
async def set_status(session: AsyncSession, org_id: uuid.UUID, actor: Actor, meeting_id: uuid.UUID, action: str,
                     audit_actor: AuditActor) -> Meeting:
    m = await require_manage(session, org_id, actor, meeting_id)
    if action == "close" and m.status == "open":
        m.status = "closed"
        audit.record(session, org_id, "meeting.closed", "meeting", m.id, audit_actor, {"title": m.title})
    elif action == "reopen" and m.status == "closed":
        m.status, m.final_start, m.final_slots = "open", None, None
        audit.record(session, org_id, "meeting.reopened", "meeting", m.id, audit_actor, {"title": m.title})
    else:
        raise DomainError("action_not_allowed", 409)
    await session.flush()
    return m


async def finalize(session: AsyncSession, org_id: uuid.UUID, actor: Actor, meeting_id: uuid.UUID, start: int, length: int,
                   audit_actor: AuditActor) -> Meeting:
    """Автор обирає підсумковий час: опитування закривається, учасники командного отримують сповіщення."""
    m = await require_manage(session, org_id, actor, meeting_id)
    if m.status != "open":
        raise DomainError("action_not_allowed", 409)
    if not rules.valid_window(grid_of(m), start, length):
        raise DomainError("slots_invalid")
    m.status, m.final_start, m.final_slots = "closed", start, length
    text = _final_text(m)
    audit.record(session, org_id, "meeting.finalized", "meeting", m.id, audit_actor, {"title": m.title, "note": text})
    await session.flush()
    if m.kind == "team":
        ids = {r.user_id for r in await _responses(session, m) if r.user_id}
        t, body = events.render_message("meeting.finalized", title=m.title, deadline=text)
        link = f"/meetings/{m.id}"
        await notif.emit(session, org_id, "meeting.finalized", ids - {actor.user_id}, title=t, text=body, link=link,
                         data={"meeting": {"id": str(m.id), "title": m.title, "when": text, "url": notif.absolute_url(link)}})
    return m


async def delete_meeting(session: AsyncSession, org_id: uuid.UUID, actor: Actor, meeting_id: uuid.UUID,
                         audit_actor: AuditActor) -> None:
    m = await require_manage(session, org_id, actor, meeting_id)
    title = m.title
    await session.delete(m)
    audit.record(session, org_id, "meeting.deleted", "meeting", meeting_id, audit_actor, {"title": title})
    await session.flush()
