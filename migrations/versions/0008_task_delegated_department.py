"""Відділ як виконавець: tasks.delegated_department_id

Revision ID: 0008
Revises: 0007
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("tasks", sa.Column("delegated_department_id", pg.UUID(as_uuid=True)))
    op.create_foreign_key("fk_tasks_delegated_department", "tasks", "departments", ["organization_id", "delegated_department_id"],
                          ["organization_id", "id"], ondelete="RESTRICT")
    op.create_index("ix_tasks_org_delegated", "tasks", ["organization_id", "delegated_department_id"])


def downgrade() -> None:
    op.drop_index("ix_tasks_org_delegated", table_name="tasks")
    op.drop_constraint("fk_tasks_delegated_department", "tasks", type_="foreignkey")
    op.drop_column("tasks", "delegated_department_id")
