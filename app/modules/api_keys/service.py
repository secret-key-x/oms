import datetime as dt
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import DomainError
from app.core.security import new_api_key, sha256_hex
from app.models import ApiKey
from app.models.base import utcnow
from app.modules.audit import service as audit
from app.modules.audit.service import AuditActor

VALID_SCOPES = ("members:read", "members:write", "links:write", "auth:issue")
LAST_USED_GRANULARITY = dt.timedelta(seconds=60)


async def create_api_key(session: AsyncSession, org_id: uuid.UUID, name: str, scopes: list[str], actor: AuditActor):
    name = name.strip()
    scopes = [s for s in dict.fromkeys(scopes) if s in VALID_SCOPES]
    if not name or len(name) > 100 or not scopes:
        raise DomainError("invalid_input")
    full, prefix, digest = new_api_key()
    key = ApiKey(organization_id=org_id, name=name, key_prefix=prefix, key_hash=digest, scopes=scopes)
    session.add(key)
    await session.flush()
    audit.record(session, org_id, "api_key.created", "api_key", key.id, actor, {"name": name, "scopes": scopes})
    return key, full  # повний ключ повертається лише тут і ніде не зберігається


async def revoke_api_key(session: AsyncSession, org_id: uuid.UUID, key_id: uuid.UUID, actor: AuditActor) -> None:
    key = (await session.execute(select(ApiKey).where(
        ApiKey.organization_id == org_id, ApiKey.id == key_id))).scalar_one_or_none()
    if key is None:
        raise DomainError("not_found", 404)
    if key.revoked_at is None:
        key.revoked_at = utcnow()
        audit.record(session, org_id, "api_key.revoked", "api_key", key.id, actor)


async def list_api_keys(session: AsyncSession, org_id: uuid.UUID) -> list[ApiKey]:
    return list((await session.execute(select(ApiKey).where(ApiKey.organization_id == org_id)
                                       .order_by(ApiKey.created_at.desc()))).scalars())


async def authenticate(session: AsyncSession, raw: str) -> ApiKey | None:
    if not raw.startswith("oms_"):
        return None
    key = (await session.execute(select(ApiKey).where(
        ApiKey.key_hash == sha256_hex(raw), ApiKey.revoked_at.is_(None)))).scalar_one_or_none()
    if key and (key.last_used_at is None or utcnow() - key.last_used_at > LAST_USED_GRANULARITY):
        key.last_used_at = utcnow()
    return key
