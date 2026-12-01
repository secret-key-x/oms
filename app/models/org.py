import datetime as dt
import uuid

from sqlalchemy import (
    BigInteger, Boolean, CheckConstraint, Date, DateTime, ForeignKeyConstraint, Index,
    String, UniqueConstraint, text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, org_fk, pk, utcnow


class Organization(Base, TimestampMixin):
    __tablename__ = "organizations"
    __table_args__ = (UniqueConstraint("slug", name="uq_organizations_slug"),)

    id: Mapped[uuid.UUID] = pk()
    name: Mapped[str] = mapped_column(String(200))
    slug: Mapped[str] = mapped_column(String(64))
    timezone: Mapped[str] = mapped_column(String(64), default="Europe/Kyiv", server_default="Europe/Kyiv")
    settings: Mapped[dict] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))


class User(Base, TimestampMixin):
    __tablename__ = "users"
    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_users_org_id"),
        UniqueConstraint("organization_id", "email", name="uq_users_org_email"),
        UniqueConstraint("organization_id", "external_id", name="uq_users_org_external_id"),
        CheckConstraint("org_role in ('owner','member')", name="ck_users_org_role"),
        Index("ix_users_org_active", "organization_id", "is_active"),
        Index("ix_users_org_updated", "organization_id", "updated_at"),
    )

    id: Mapped[uuid.UUID] = pk()
    organization_id: Mapped[uuid.UUID] = org_fk()
    first_name: Mapped[str] = mapped_column(String(100))
    last_name: Mapped[str] = mapped_column(String(100))
    org_role: Mapped[str] = mapped_column(String(16), default="member", server_default="member")
    email: Mapped[str | None] = mapped_column(String(254))
    password_hash: Mapped[str | None] = mapped_column(String(255))
    birth_date: Mapped[dt.date | None] = mapped_column(Date)
    group_name: Mapped[str | None] = mapped_column(String(64))
    external_id: Mapped[str | None] = mapped_column(String(128))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))


class TelegramAccount(Base, TimestampMixin):
    __tablename__ = "telegram_accounts"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "user_id"], ["users.organization_id", "users.id"],
            name="fk_telegram_accounts_user", ondelete="CASCADE",
        ),
        UniqueConstraint("organization_id", "user_id", name="uq_telegram_accounts_org_user"),
        UniqueConstraint("organization_id", "telegram_id", name="uq_telegram_accounts_org_tgid"),
        CheckConstraint("status in ('unlinked','confirmed')", name="ck_telegram_accounts_status"),
        CheckConstraint("source in ('integration_api','bot','mini_app','web')", name="ck_telegram_accounts_source"),
        CheckConstraint(
            "status <> 'confirmed' OR telegram_id IS NOT NULL", name="ck_telegram_accounts_confirmed_has_id"
        ),
        Index("ix_telegram_accounts_org_username", "organization_id", "username"),
        Index("ix_telegram_accounts_tgid", "telegram_id"),
    )

    id: Mapped[uuid.UUID] = pk()
    organization_id: Mapped[uuid.UUID] = org_fk()
    user_id: Mapped[uuid.UUID] = mapped_column()
    telegram_id: Mapped[int | None] = mapped_column(BigInteger)
    username: Mapped[str | None] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(16), default="unlinked", server_default="unlinked")
    source: Mapped[str] = mapped_column(String(24), default="integration_api", server_default="integration_api")
    linked_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))


class OneTimeCode(Base):
    """Одноразові коди: purpose='link' (прив'язка Telegram) або 'login' (вхід на сайт)."""

    __tablename__ = "one_time_codes"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "user_id"], ["users.organization_id", "users.id"],
            name="fk_one_time_codes_user", ondelete="CASCADE",
        ),
        UniqueConstraint("code_hash", name="uq_one_time_codes_hash"),
        CheckConstraint("purpose in ('link','login')", name="ck_one_time_codes_purpose"),
        Index("ix_one_time_codes_user", "organization_id", "user_id", "purpose"),
    )

    id: Mapped[uuid.UUID] = pk()
    organization_id: Mapped[uuid.UUID] = org_fk()
    user_id: Mapped[uuid.UUID] = mapped_column()
    purpose: Mapped[str] = mapped_column(String(16))
    code_hash: Mapped[str] = mapped_column(String(64))
    expires_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
