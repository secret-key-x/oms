import asyncio
import os

from sqlalchemy.ext.asyncio import create_async_engine


def test_models_match_migrations():
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext

    from app.models import Base

    async def run():
        engine = create_async_engine(os.environ["TEST_DATABASE_URL"])
        async with engine.connect() as conn:
            def check(sync_conn):
                ctx = MigrationContext.configure(sync_conn, opts={"compare_type": True})
                return compare_metadata(ctx, Base.metadata)
            diff = await conn.run_sync(check)
        await engine.dispose()
        return diff

    assert asyncio.run(run()) == []
