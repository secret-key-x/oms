import uuid
from dataclasses import dataclass

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.errors import DomainError
from app.core.ratelimit import RateLimiter
from app.modules.api_keys import service as keys
from app.modules.audit.service import AuditActor

_bearer = HTTPBearer(auto_error=False)
_limiter = RateLimiter(limit=300, window_seconds=60)  # на ключ; для кількох процесів потрібен Redis


@dataclass(frozen=True)
class Principal:
    key_id: uuid.UUID
    org_id: uuid.UUID
    scopes: tuple[str, ...]

    @property
    def audit_actor(self) -> AuditActor:
        return AuditActor(api_key_id=self.key_id)


def require_scope(scope: str):
    async def dep(
        creds: HTTPAuthorizationCredentials | None = Depends(_bearer),
        session: AsyncSession = Depends(get_session),
    ) -> Principal:
        if creds is None:
            raise DomainError("api_key_missing", 401)
        key = await keys.authenticate(session, creds.credentials)
        if key is None:
            raise DomainError("api_key_invalid", 401)
        if scope not in key.scopes:
            raise DomainError("scope_missing", 403)
        if not _limiter.allow(str(key.id)):
            raise DomainError("too_many_requests", 429)
        await session.commit()  # зберігає last_used_at і для запитів лише на читання
        return Principal(key.id, key.organization_id, tuple(key.scopes))

    return dep
