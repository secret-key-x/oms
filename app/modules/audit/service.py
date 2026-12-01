import datetime as dt
import uuid
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.models import AuditLog


@dataclass(frozen=True)
class AuditActor:
    user_id: uuid.UUID | None = None
    api_key_id: uuid.UUID | None = None


def _jsonable(v):
    if isinstance(v, (dt.date, dt.datetime)):
        return v.isoformat()
    if isinstance(v, uuid.UUID):
        return str(v)
    if isinstance(v, dict):
        return {k: _jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_jsonable(x) for x in v]
    return v


def record(
    session: AsyncSession, org_id: uuid.UUID, action: str, entity_type: str,
    entity_id: uuid.UUID | None, actor: AuditActor, diff: dict | None = None,
) -> None:
    """Пише в ту саму транзакцію, що й зміна: або є і зміна, і запис, або нічого."""
    session.add(AuditLog(
        organization_id=org_id, actor_user_id=actor.user_id, api_key_id=actor.api_key_id,
        action=action, entity_type=entity_type, entity_id=entity_id, diff=_jsonable(diff or {}),
    ))
