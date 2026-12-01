"""Етап 5: сповіщення, webhook, нагадування, системні завдання

Revision ID: 0003
Revises: 0002
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

NOW = sa.text("now()")
USER = ["users.organization_id", "users.id"]


def _org():
    return sa.Column("organization_id", pg.UUID(as_uuid=True), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)


def upgrade() -> None:
    op.add_column("tasks", sa.Column("system_key", sa.String(160)))
    op.add_column("tasks", sa.Column("reminder_step", sa.SmallInteger(), nullable=False, server_default=sa.text("0")))
    op.create_unique_constraint("uq_tasks_org_system_key", "tasks", ["organization_id", "system_key"])
    op.create_index("ix_tasks_reminders", "tasks", ["deadline"],
                    postgresql_where=sa.text("reminder_step < 4 AND deadline IS NOT NULL"))

    op.create_table(
        "notifications",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        _org(),
        sa.Column("user_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("event", sa.String(48), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("link", sa.String(300)),
        sa.Column("payload", pg.JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("dedup_key", sa.String(200)),
        sa.Column("read_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["organization_id", "user_id"], USER, name="fk_notifications_user", ondelete="CASCADE"),
        sa.UniqueConstraint("organization_id", "user_id", "dedup_key", name="uq_notifications_dedup"),
    )
    op.create_index("ix_notifications_user_created", "notifications", ["organization_id", "user_id", "created_at"])
    op.create_index("ix_notifications_unread", "notifications", ["organization_id", "user_id"],
                    postgresql_where=sa.text("read_at IS NULL"))

    op.create_table(
        "notification_settings",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        _org(),
        sa.Column("user_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("bot_enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.ForeignKeyConstraint(["organization_id", "user_id"], USER, name="fk_notification_settings_user", ondelete="CASCADE"),
        sa.UniqueConstraint("organization_id", "user_id", name="uq_notification_settings_user"),
    )

    op.create_table(
        "webhook_endpoints",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        _org(),
        sa.Column("direction", sa.String(3), nullable=False, server_default="out"),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("url", sa.String(500), nullable=False),
        sa.Column("secret_encrypted", sa.Text(), nullable=False),
        sa.Column("events", pg.ARRAY(sa.String(48)), nullable=False, server_default=sa.text("'{}'::varchar[]")),
        sa.Column("only_linked", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.CheckConstraint("direction in ('out','in')", name="ck_webhook_endpoints_direction"),
    )
    op.create_index("ix_webhook_endpoints_org", "webhook_endpoints", ["organization_id"])

    op.create_table(
        "webhook_deliveries",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        _org(),
        sa.Column("endpoint_id", pg.UUID(as_uuid=True), sa.ForeignKey("webhook_endpoints.id", ondelete="CASCADE"), nullable=False),
        sa.Column("event", sa.String(48), nullable=False),
        sa.Column("event_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("payload", pg.JSONB, nullable=False),
        sa.Column("status", sa.String(12), nullable=False, server_default="pending"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_status_code", sa.Integer()),
        sa.Column("last_error", sa.String(300)),
        sa.Column("delivered_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("status in ('pending','delivered','failed')", name="ck_webhook_deliveries_status"),
        sa.UniqueConstraint("endpoint_id", "event_id", name="uq_webhook_deliveries_event"),
    )
    op.create_index("ix_webhook_deliveries_due", "webhook_deliveries", ["next_attempt_at"],
                    postgresql_where=sa.text("status = 'pending'"))
    op.create_index("ix_webhook_deliveries_org_created", "webhook_deliveries", ["organization_id", "created_at"])


def downgrade() -> None:
    for t in ("webhook_deliveries", "webhook_endpoints", "notification_settings", "notifications"):
        op.drop_table(t)
    op.drop_index("ix_tasks_reminders", table_name="tasks")
    op.drop_constraint("uq_tasks_org_system_key", "tasks", type_="unique")
    op.drop_column("tasks", "reminder_step")
    op.drop_column("tasks", "system_key")
