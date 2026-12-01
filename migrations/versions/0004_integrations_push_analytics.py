"""Етап 6: вхідні webhook, Web Push, індекси для аналітики

Revision ID: 0004
Revises: 0003
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

NOW = sa.text("now()")


def _org():
    return sa.Column("organization_id", pg.UUID(as_uuid=True), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)


def upgrade() -> None:
    op.create_index("ix_tasks_org_created", "tasks", ["organization_id", "created_at"])
    op.create_index("ix_tasks_org_completed", "tasks", ["organization_id", "completed_at"],
                    postgresql_where=sa.text("completed_at IS NOT NULL"))

    op.create_table(
        "inbound_endpoints",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        _org(),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("token_prefix", sa.String(8), nullable=False),
        sa.Column("secret_encrypted", sa.Text()),
        sa.Column("sig_scheme", sa.String(16), nullable=False, server_default="none"),
        sa.Column("sig_header", sa.String(64), nullable=False, server_default="X-Signature"),
        sa.Column("event_source", sa.String(80)),
        sa.Column("dedup_source", sa.String(80)),
        sa.Column("rules", pg.JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.UniqueConstraint("token_hash", name="uq_inbound_endpoints_token"),
        sa.CheckConstraint("sig_scheme in ('none','hmac_sha256')", name="ck_inbound_endpoints_sig"),
    )
    op.create_index("ix_inbound_endpoints_org", "inbound_endpoints", ["organization_id"])

    op.create_table(
        "inbound_events",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        _org(),
        sa.Column("endpoint_id", pg.UUID(as_uuid=True), sa.ForeignKey("inbound_endpoints.id", ondelete="CASCADE"), nullable=False),
        sa.Column("external_id", sa.String(200), nullable=False),
        sa.Column("event_type", sa.String(120)),
        sa.Column("signature_ok", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("status", sa.String(12), nullable=False, server_default="pending"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("payload", pg.JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("result", pg.JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("error", sa.String(300)),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("processed_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("endpoint_id", "external_id", name="uq_inbound_events_external"),
        sa.CheckConstraint("status in ('pending','processed','ignored','failed')", name="ck_inbound_events_status"),
    )
    op.create_index("ix_inbound_events_due", "inbound_events", ["next_attempt_at"], postgresql_where=sa.text("status = 'pending'"))
    op.create_index("ix_inbound_events_org_received", "inbound_events", ["organization_id", "received_at"])

    op.create_table(
        "push_subscriptions",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        _org(),
        sa.Column("user_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("endpoint", sa.String(600), nullable=False),
        sa.Column("p256dh", sa.String(200), nullable=False),
        sa.Column("auth", sa.String(100), nullable=False),
        sa.Column("user_agent", sa.String(200)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_success_at", sa.DateTime(timezone=True)),
        sa.ForeignKeyConstraint(["organization_id", "user_id"], ["users.organization_id", "users.id"],
                                name="fk_push_subscriptions_user", ondelete="CASCADE"),
        sa.UniqueConstraint("endpoint", name="uq_push_subscriptions_endpoint"),
    )
    op.create_index("ix_push_subscriptions_user", "push_subscriptions", ["organization_id", "user_id"])

    op.create_table(
        "push_deliveries",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        _org(),
        sa.Column("subscription_id", pg.UUID(as_uuid=True), sa.ForeignKey("push_subscriptions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("event_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("payload", pg.JSONB, nullable=False),
        sa.Column("status", sa.String(12), nullable=False, server_default="pending"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_status_code", sa.Integer()),
        sa.Column("last_error", sa.String(300)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("status in ('pending','delivered','failed')", name="ck_push_deliveries_status"),
        sa.UniqueConstraint("subscription_id", "event_id", name="uq_push_deliveries_event"),
    )
    op.create_index("ix_push_deliveries_due", "push_deliveries", ["next_attempt_at"], postgresql_where=sa.text("status = 'pending'"))


def downgrade() -> None:
    for t in ("push_deliveries", "push_subscriptions", "inbound_events", "inbound_endpoints"):
        op.drop_table(t)
    op.drop_index("ix_tasks_org_completed", table_name="tasks")
    op.drop_index("ix_tasks_org_created", table_name="tasks")
