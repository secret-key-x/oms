import datetime as dt
import uuid

from sqlalchemy import (
    ARRAY, Boolean, CheckConstraint, DateTime, ForeignKey, ForeignKeyConstraint, Index, Integer, String, Text,
    UniqueConstraint, text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, org_fk, pk, utcnow

_USER = ["users.organization_id", "users.id"]


class Notification(Base):
    """Внутрішнє сповіщення (дзвіночок). id збігається з id події, яку отримує бот."""

    __tablename__ = "notifications"
    __table_args__ = (
        ForeignKeyConstraint(["organization_id", "user_id"], _USER, name="fk_notifications_user", ondelete="CASCADE"),
        UniqueConstraint("organization_id", "user_id", "dedup_key", name="uq_notifications_dedup"),
        Index("ix_notifications_user_created", "organization_id", "user_id", "created_at"),
        Index("ix_notifications_unread", "organization_id", "user_id", postgresql_where=text("read_at IS NULL")),
    )

    id: Mapped[uuid.UUID] = pk()
    organization_id: Mapped[uuid.UUID] = org_fk()
    user_id: Mapped[uuid.UUID] = mapped_column()
    event: Mapped[str] = mapped_column(String(48))
    title: Mapped[str] = mapped_column(String(200))
    body: Mapped[str] = mapped_column(Text)
    link: Mapped[str | None] = mapped_column(String(300))
    payload: Mapped[dict] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    dedup_key: Mapped[str | None] = mapped_column(String(200))
    read_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class NotificationSetting(Base, TimestampMixin):
    __tablename__ = "notification_settings"
    __table_args__ = (
        ForeignKeyConstraint(["organization_id", "user_id"], _USER, name="fk_notification_settings_user", ondelete="CASCADE"),
        UniqueConstraint("organization_id", "user_id", name="uq_notification_settings_user"),
    )

    id: Mapped[uuid.UUID] = pk()
    organization_id: Mapped[uuid.UUID] = org_fk()
    user_id: Mapped[uuid.UUID] = mapped_column()
    bot_enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))


class WebhookEndpoint(Base, TimestampMixin):
    """Адреса, на яку OMS надсилає події (ваш бот). Секрет зберігається зашифрованим (потрібен для підпису)."""

    __tablename__ = "webhook_endpoints"
    __table_args__ = (
        CheckConstraint("direction in ('out','in')", name="ck_webhook_endpoints_direction"),
        Index("ix_webhook_endpoints_org", "organization_id"),
    )

    id: Mapped[uuid.UUID] = pk()
    organization_id: Mapped[uuid.UUID] = org_fk()
    direction: Mapped[str] = mapped_column(String(3), default="out", server_default="out")
    name: Mapped[str] = mapped_column(String(100))
    url: Mapped[str] = mapped_column(String(500))
    secret_encrypted: Mapped[str] = mapped_column(Text)
    events: Mapped[list[str]] = mapped_column(ARRAY(String(48)), default=list, server_default=text("'{}'::varchar[]"))
    only_linked: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))


class WebhookDelivery(Base):
    __tablename__ = "webhook_deliveries"
    __table_args__ = (
        CheckConstraint("status in ('pending','delivered','failed')", name="ck_webhook_deliveries_status"),
        UniqueConstraint("endpoint_id", "event_id", name="uq_webhook_deliveries_event"),
        Index("ix_webhook_deliveries_due", "next_attempt_at", postgresql_where=text("status = 'pending'")),
        Index("ix_webhook_deliveries_org_created", "organization_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = pk()
    organization_id: Mapped[uuid.UUID] = org_fk()
    endpoint_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("webhook_endpoints.id", ondelete="CASCADE"))
    event: Mapped[str] = mapped_column(String(48))
    event_id: Mapped[uuid.UUID] = mapped_column()
    payload: Mapped[dict] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(12), default="pending", server_default="pending")
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    next_attempt_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_status_code: Mapped[int | None] = mapped_column(Integer)
    last_error: Mapped[str | None] = mapped_column(String(300))
    delivered_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
