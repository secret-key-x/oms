import datetime as dt
import uuid
from zoneinfo import ZoneInfo

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import ApiKey, AuditLog, User
from app.modules.audit import labels


def parse_date(raw: str | None) -> dt.date | None:
    try:
        return dt.date.fromisoformat(raw) if raw else None
    except ValueError:
        return None


def _bounds(date_from: dt.date | None, date_to: dt.date | None, tz: str):
    zone = ZoneInfo(tz)
    start = dt.datetime.combine(date_from, dt.time.min, tzinfo=zone).astimezone(dt.timezone.utc) if date_from else None
    end = (dt.datetime.combine(date_to + dt.timedelta(days=1), dt.time.min, tzinfo=zone).astimezone(dt.timezone.utc)
           if date_to else None)
    return start, end


def _entity_link(entity_type: str, entity_id) -> str | None:
    if entity_id is None:
        return None
    return {"task": f"/tasks/{entity_id}", "department": f"/departments/{entity_id}", "meeting": f"/meetings/{entity_id}"}.get(entity_type)


async def list_entries(session: AsyncSession, org_id: uuid.UUID, tz: str, *, category: str = "all", actor: str = "",
                       date_from: dt.date | None = None, date_to: dt.date | None = None, limit: int = 50,
                       offset: int = 0) -> tuple[list[dict], int]:
    stmt = select(AuditLog).where(AuditLog.organization_id == org_id)
    prefixes = labels.CATEGORIES.get(category, labels.CATEGORIES["all"])[1]
    if prefixes:
        stmt = stmt.where(or_(*[AuditLog.action.startswith(p, autoescape=True) for p in prefixes]))
    if actor == "api":
        stmt = stmt.where(AuditLog.api_key_id.is_not(None))
    elif actor == "system":
        stmt = stmt.where(AuditLog.actor_user_id.is_(None), AuditLog.api_key_id.is_(None))
    elif actor:
        try:
            stmt = stmt.where(AuditLog.actor_user_id == uuid.UUID(actor))
        except ValueError:
            pass
    start, end = _bounds(date_from, date_to, tz)
    if start:
        stmt = stmt.where(AuditLog.created_at >= start)
    if end:
        stmt = stmt.where(AuditLog.created_at < end)
    total = (await session.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one()
    rows = list((await session.execute(stmt.order_by(AuditLog.id.desc()).limit(limit).offset(offset))).scalars())
    user_ids = {r.actor_user_id for r in rows if r.actor_user_id}
    key_ids = {r.api_key_id for r in rows if r.api_key_id}
    users = {u.id: f"{u.last_name} {u.first_name}" for u in (await session.execute(
        select(User).where(User.organization_id == org_id, User.id.in_(user_ids)))).scalars()} if user_ids else {}
    keys = {k.id: k.name for k in (await session.execute(
        select(ApiKey).where(ApiKey.organization_id == org_id, ApiKey.id.in_(key_ids)))).scalars()} if key_ids else {}
    entries = []
    for r in rows:
        who = users.get(r.actor_user_id) if r.actor_user_id else (f"API-ключ «{keys.get(r.api_key_id, 'видалений')}»" if r.api_key_id else "Система")
        entries.append({"at": r.created_at, "who": who or "Видалений учасник", "label": labels.label(r.action),
                        "action": r.action, "summary": labels.summarize(r.action, r.diff),
                        "link": _entity_link(r.entity_type, r.entity_id)})
    return entries, total


async def actor_options(session: AsyncSession, org_id: uuid.UUID) -> list[dict]:
    ids = (await session.execute(select(AuditLog.actor_user_id).where(
        AuditLog.organization_id == org_id, AuditLog.actor_user_id.is_not(None)).distinct().limit(200))).scalars().all()
    if not ids:
        return []
    rows = (await session.execute(select(User.id, User.first_name, User.last_name).where(
        User.organization_id == org_id, User.id.in_(ids)).order_by(User.last_name))).all()
    return [{"id": r.id, "name": f"{r.last_name} {r.first_name}"} for r in rows]
