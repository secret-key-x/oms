from collections.abc import Awaitable, Callable

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import DomainError
from app.models import IdempotencyKey
from app.modules.integration_api.deps import Principal


async def _find(session: AsyncSession, p: Principal, key: str) -> IdempotencyKey | None:
    return (await session.execute(select(IdempotencyKey).where(
        IdempotencyKey.api_key_id == p.key_id, IdempotencyKey.key == key))).scalar_one_or_none()


def _replay(row: IdempotencyKey, request_hash: str) -> tuple[int, dict]:
    if row.request_hash != request_hash:
        raise DomainError("idempotency_key_reused", 422)
    return row.status_code, row.response


async def run_idempotent(
    session: AsyncSession, p: Principal, key: str | None, request_hash: str,
    handler: Callable[[], Awaitable[tuple[int, dict]]],
) -> tuple[int, dict]:
    """Без ключа просто виконує handler. З ключем повторний запит повертає збережену відповідь."""
    if not key:
        return await handler()
    key = key[:128]
    existing = await _find(session, p, key)
    if existing:
        return _replay(existing, request_hash)
    status, body = await handler()
    session.add(IdempotencyKey(organization_id=p.org_id, api_key_id=p.key_id, key=key,
                               request_hash=request_hash, status_code=status, response=body))
    try:
        await session.flush()
    except IntegrityError:
        # паралельний запит із тим самим ключем встиг першим: наша робота відкочується, віддаємо його відповідь
        await session.rollback()
        existing = await _find(session, p, key)
        if existing is None:
            raise
        return _replay(existing, request_hash)
    return status, body
