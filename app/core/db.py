from collections.abc import AsyncIterator

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import get_settings

_s = get_settings()
_kwargs = {"poolclass": NullPool} if _s.app_env == "test" else {"pool_pre_ping": True, "pool_size": 10}
engine = create_async_engine(_s.database_url, **_kwargs)
SessionLocal = async_sessionmaker(engine, expire_on_commit=False)


async def get_session() -> AsyncIterator[AsyncSession]:
    """Сесія на запит. Коміт робить обробник явно; без коміту все відкочується."""
    async with SessionLocal() as session:
        yield session
