"""Інтеграційні тести потребують PostgreSQL: TEST_DATABASE_URL=postgresql+asyncpg://oms:oms@localhost:5432/oms_test
УВАГА: схема public у цій базі буде повністю очищена."""
import asyncio
import os
import uuid

import pytest
import pytest_asyncio

TEST_DB = os.environ.get("TEST_DATABASE_URL")
collect_ignore_glob = [] if TEST_DB else ["test_*.py"]

if TEST_DB:
    os.environ["DATABASE_URL"] = TEST_DB
    os.environ["APP_ENV"] = "test"
    os.environ["COOKIE_SECURE"] = "false"
    from cryptography.fernet import Fernet
    os.environ.setdefault("SECRETS_KEY", Fernet.generate_key().decode())
    os.environ["WEBHOOK_ALLOW_PRIVATE"] = "true"  # у тестах DNS не потрібен; перевірки SSRF вмикаються окремо
    os.environ["PUBLIC_BASE_URL"] = "https://oms.test"


@pytest.fixture(scope="session", autouse=True)
def migrated():
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine

    async def reset():
        engine = create_async_engine(TEST_DB)
        async with engine.begin() as c:
            await c.execute(text("drop schema public cascade"))
            await c.execute(text("create schema public"))
        await engine.dispose()

    asyncio.run(reset())
    command.upgrade(Config("alembic.ini"), "head")  # заодно перевіряє саму міграцію


@pytest_asyncio.fixture
async def db():
    from sqlalchemy import text

    from app.core.db import SessionLocal, engine
    from app.models import Base

    names = ", ".join(t.name for t in Base.metadata.sorted_tables)
    async with engine.begin() as c:
        await c.execute(text(f"TRUNCATE {names} RESTART IDENTITY CASCADE"))
    async with SessionLocal() as s:
        yield s


@pytest_asyncio.fixture
async def client():
    import httpx

    from app.main import app

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        yield c


class Seed:
    def __init__(self, db):
        self.db = db

    async def org(self, slug="org1"):
        from app.models import Organization
        o = Organization(name=slug.upper(), slug=slug)
        self.db.add(o)
        await self.db.commit()
        return o

    async def dept(self, org, name):
        from app.models import Department
        d = Department(organization_id=org.id, name=name)
        self.db.add(d)
        await self.db.commit()
        return d

    async def user(self, org, first="Іван", last="Тест", role="member", dept=None, head=False,
                   tg_id=None, username=None, email=None, password=None):
        from app.core.security import hash_password
        from app.models import DepartmentMembership, TelegramAccount, User
        u = User(organization_id=org.id, first_name=first, last_name=last, org_role=role, email=email,
                 password_hash=hash_password(password) if password else None)
        self.db.add(u)
        await self.db.flush()
        if dept:
            self.db.add(DepartmentMembership(organization_id=org.id, user_id=u.id, department_id=dept.id, is_head=head))
        if tg_id or username:
            self.db.add(TelegramAccount(organization_id=org.id, user_id=u.id, telegram_id=tg_id, username=username,
                                        status="confirmed" if tg_id else "unlinked"))
        await self.db.commit()
        return u

    async def api_key(self, org, scopes=None):
        from app.modules.api_keys import service as keys
        from app.modules.audit.service import AuditActor
        _, full = await keys.create_api_key(self.db, org.id, "test", scopes or list(keys.VALID_SCOPES), AuditActor())
        await self.db.commit()
        return full

    async def endpoint(self, org, url="https://bot.example.com/hook", events=None, only_linked=True, name="Бот"):
        from app.modules.audit.service import AuditActor
        from app.modules.webhooks import service as webhooks
        ep, secret = await webhooks.create_endpoint(self.db, org.id, name, url, events or [], only_linked, AuditActor())
        await self.db.commit()
        return ep, secret

    async def web_headers(self, user):
        """Заголовки залогіненого користувача (cookie + CSRF) без проходження форми входу."""
        from app.modules.auth import service as auth
        token, ws = await auth.create_session(self.db, user.organization_id, user.id, 1)
        await self.db.commit()
        return {"Cookie": f"oms_session={token}", "X-CSRF-Token": ws.csrf_token}


@pytest_asyncio.fixture
async def seed(db):
    return Seed(db)


def bearer(key):
    return {"Authorization": f"Bearer {key}"}
