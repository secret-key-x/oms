"""Гнучкі нагадування: tasks.reminder_rules, tasks.next_reminder_at

Revision ID: 0009
Revises: 0008
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("tasks", sa.Column("reminder_rules", pg.JSONB()))
    op.add_column("tasks", sa.Column("next_reminder_at", sa.DateTime(timezone=True)))
    op.drop_index("ix_tasks_reminders", table_name="tasks")
    op.create_index("ix_tasks_reminders", "tasks", ["next_reminder_at"],
                    postgresql_where=sa.text("deadline IS NOT NULL AND status NOT IN ('done', 'cancelled')"))


def downgrade() -> None:
    op.drop_index("ix_tasks_reminders", table_name="tasks")
    op.create_index("ix_tasks_reminders", "tasks", ["deadline"],
                    postgresql_where=sa.text("reminder_step < 4 AND deadline IS NOT NULL"))
    op.drop_column("tasks", "next_reminder_at")
    op.drop_column("tasks", "reminder_rules")
