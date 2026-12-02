"""Початкове налаштування: python -m app.cli create-org ... | create-api-key ..."""
import argparse
import asyncio
import datetime as dt
import getpass
import sys

from sqlalchemy import delete, select

from app.core.config import get_settings
from app.core.db import SessionLocal
from app.core.security import hash_password
from app.models import Organization, User, WebSession
from app.modules.api_keys import service as keys
from app.modules.audit.service import AuditActor
from app.modules.auth import service as auth


async def create_org(a) -> None:
    password = a.password or getpass.getpass("Пароль Голови організації (мін. 12 символів): ")
    if len(password) < 12:
        sys.exit("Пароль закороткий.")
    async with SessionLocal() as s:
        if (await s.execute(select(Organization.id).where(Organization.slug == a.slug))).first():
            sys.exit("Організація з таким slug уже існує.")
        org = Organization(name=a.name, slug=a.slug)
        s.add(org)
        await s.flush()
        owner = User(organization_id=org.id, first_name=a.first_name, last_name=a.last_name, org_role="owner",
                     email=a.email.strip().lower(), password_hash=hash_password(password))
        s.add(owner)
        await s.flush()
        ttl = dt.timedelta(hours=get_settings().link_code_ttl_hours)
        code, _ = await auth.issue_one_time_code(s, org.id, owner.id, "link", ttl)
        await s.commit()
    print(f"Організацію «{a.name}» створено. Голова: {a.email}")
    print(f"Код прив'язки Telegram для Голови (передайте боту в /links/confirm): {code}")
    print(f"Організація: id={org.id}")


async def create_key(a) -> None:
    async with SessionLocal() as s:
        org = (await s.execute(select(Organization).where(Organization.slug == a.org))).scalar_one_or_none()
        if org is None:
            sys.exit("Організацію не знайдено.")
        key, full = await keys.create_api_key(s, org.id, a.name, a.scopes, AuditActor())
        await s.commit()
    print("Ключ показується один раз. Збережіть його:\n" + full)


async def set_password(a) -> None:
    """Аварійне відновлення: задає новий пароль Голови й завершує всі його сесії."""
    password = a.password or getpass.getpass("Новий пароль Голови (мін. 12 символів): ")
    if len(password) < 12:
        sys.exit("Пароль закороткий.")
    async with SessionLocal() as s:
        stmt = (select(User).join(Organization, Organization.id == User.organization_id)
                .where(User.email == a.email.strip().lower(), User.org_role == "owner", User.is_active.is_(True))
                .order_by(User.created_at))
        if a.org:
            stmt = stmt.where(Organization.slug == a.org)
        user = (await s.execute(stmt)).scalars().first()
        if user is None:
            sys.exit("Голову з такою поштою не знайдено.")
        user.password_hash = hash_password(password)
        await s.execute(delete(WebSession).where(WebSession.organization_id == user.organization_id,
                                                 WebSession.user_id == user.id))
        await s.commit()
    print(f"Пароль для {a.email} змінено, усі сесії завершено.")


def main() -> None:
    p = argparse.ArgumentParser(prog="python -m app.cli")
    sub = p.add_subparsers(dest="cmd", required=True)
    o = sub.add_parser("create-org")
    for arg in ("name", "slug", "first-name", "last-name", "email"):
        o.add_argument(f"--{arg}", required=True)
    o.add_argument("--password")
    sub.add_parser("gen-secrets-key", help="згенерувати SECRETS_KEY для .env")
    sp = sub.add_parser("set-password", help="задати новий пароль Голови (якщо забули)")
    sp.add_argument("--email", required=True)
    sp.add_argument("--org", help="slug організації, якщо така пошта є в кількох")
    sp.add_argument("--password")
    sub.add_parser("gen-vapid-keys", help="згенерувати ключі VAPID для Web Push")
    k = sub.add_parser("create-api-key")
    k.add_argument("--org", required=True, help="slug організації")
    k.add_argument("--name", required=True)
    k.add_argument("--scopes", nargs="+", default=list(keys.VALID_SCOPES))
    a = p.parse_args()
    if a.cmd == "gen-vapid-keys":
        from app.modules.push.vapid import generate_keys
        private, public = generate_keys()
        print(f"VAPID_PRIVATE_KEY={private}\nVAPID_PUBLIC_KEY={public}")
        return
    if a.cmd == "gen-secrets-key":
        from cryptography.fernet import Fernet
        print(Fernet.generate_key().decode())
        return
    handlers = {"create-org": create_org, "create-api-key": create_key, "set-password": set_password}
    asyncio.run(handlers[a.cmd](a))


if __name__ == "__main__":
    main()
