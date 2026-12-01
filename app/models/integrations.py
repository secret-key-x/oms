import datetime as dt
import uuid

from sqlalchemy import (
    Boolean, CheckConstraint, DateTime, ForeignKey, ForeignKeyConstraint, Index, Integer, String, Text,
    UniqueConstraint, text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, org_fk, pk, utcnow


class InboundEndpoint(Base, TimestampMixin):
    """Вхідний webhook: унікальна адреса /hooks/in/<токен> (в БД лише хеш токена), правила подія -> дія."""

    __tablename__ = "inbound_endpoints"
    __table_args__ = (
        UniqueConstraint("token_hash", name="uq_inbound_endpoints_token"),
        CheckConstraint("sig_scheme in ('none','hmac_sha256')", name="ck_inbound_endpoints_sig"),
        Index("ix_inbound_endpoints_org", "organization_id"),
    )

    id: Mapped[uuid.UUID] = pk()
    organization_id: Mapped[uuid.UUID] = org_fk()
    name: Mapped[str] = mapped_column(String(100))
    token_hash: Mapped[str] = mapped_column(String(64))
    token_prefix: Mapped[str] = mapped_column(String(8))
    secret_encrypted: Mapped[str | None] = mapped_column(Text)
    sig_scheme: Mapped[str] = mapped_column(String(16), default="none", server_default="none")
    sig_header: Mapped[str] = mapped_column(String(64), default="X-Signature", server_default="X-Signature")
    event_source: Mapped[str | None] = mapped_column(String(80))
    dedup_source: Mapped[str | None] = mapped_column(String(80))
    rules: Mapped[list] = mapped_column(JSONB, default=list, server_default=text("'[]'::jsonb"))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))


class InboundEvent(Base):
    __tablename__ = "inbound_events"
    __table_args__ = (
        UniqueConstraint("endpoint_id", "external_id", name="uq_inbound_events_external"),
        CheckConstraint("status in ('pending','processed','ignored','failed')", name="ck_inbound_events_status"),
        Index("ix_inbound_events_due", "next_attempt_at", postgresql_where=text("status = 'pending'")),
        Index("ix_inbound_events_org_received", "organization_id", "received_at"),
    )

    id: Mapped[uuid.UUID] = pk()
    organization_id: Mapped[uuid.UUID] = org_fk()
    endpoint_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("inbound_endpoints.id", ondelete="CASCADE"))
    external_id: Mapped[str] = mapped_column(String(200))
    event_type: Mapped[str | None] = mapped_column(String(120))
    signature_ok: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    status: Mapped[str] = mapped_column(String(12), default="pending", server_default="pending")
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    next_attempt_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    payload: Mapped[dict | list] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    result: Mapped[list] = mapped_column(JSONB, default=list, server_default=text("'[]'::jsonb"))
    error: Mapped[str | None] = mapped_column(String(300))
    received_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    processed_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))


class PushSubscription(Base):
    __tablename__ = "push_subscriptions"
    __table_args__ = (
        ForeignKeyConstraint(["organization_id", "user_id"], ["users.organization_id", "users.id"],
                             name="fk_push_subscriptions_user", ondelete="CASCADE"),
        UniqueConstraint("endpoint", name="uq_push_subscriptions_endpoint"),
        Index("ix_push_subscriptions_user", "organization_id", "user_id"),
    )

    id: Mapped[uuid.UUID] = pk()
    organization_id: Mapped[uuid.UUID] = org_fk()
    user_id: Mapped[uuid.UUID] = mapped_column()
    endpoint: Mapped[str] = mapped_column(String(600))
    p256dh: Mapped[str] = mapped_column(String(200))
    auth: Mapped[str] = mapped_column(String(100))
    user_agent: Mapped[str | None] = mapped_column(String(200))
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_success_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))


class PushDelivery(Base):
    __tablename__ = "push_deliveries"
    __table_args__ = (
        CheckConstraint("status in ('pending','delivered','failed')", name="ck_push_deliveries_status"),
        UniqueConstraint("subscription_id", "event_id", name="uq_push_deliveries_event"),
        Index("ix_push_deliveries_due", "next_attempt_at", postgresql_where=text("status = 'pending'")),
    )

    id: Mapped[uuid.UUID] = pk()
    organization_id: Mapped[uuid.UUID] = org_fk()
    subscription_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("push_subscriptions.id", ondelete="CASCADE"))
    event_id: Mapped[uuid.UUID] = mapped_column()
    payload: Mapped[dict] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(12), default="pending", server_default="pending")
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    next_attempt_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_status_code: Mapped[int | None] = mapped_column(Integer)
    last_error: Mapped[str | None] = mapped_column(String(300))
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
