"""Етап 7: проєкти та Kanban-дошка

Revision ID: 0005
Revises: 0004
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

NOW = sa.text("now()")
USER = ["users.organization_id", "users.id"]


def upgrade() -> None:
    op.create_table(
        "projects",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column("organization_id", pg.UUID(as_uuid=True), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("description", sa.Text()),
        sa.Column("color", sa.String(16), nullable=False, server_default="violet"),
        sa.Column("status", sa.String(12), nullable=False, server_default="active"),
        sa.Column("lead_id", pg.UUID(as_uuid=True)),
        sa.Column("department_id", pg.UUID(as_uuid=True)),
        sa.Column("created_by", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("deadline", sa.Date()),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.UniqueConstraint("organization_id", "id", name="uq_projects_org_id"),
        sa.ForeignKeyConstraint(["organization_id", "lead_id"], USER, name="fk_projects_lead", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["organization_id", "created_by"], USER, name="fk_projects_created_by", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["organization_id", "department_id"], ["departments.organization_id", "departments.id"],
                                name="fk_projects_department", ondelete="RESTRICT"),
        sa.CheckConstraint("status in ('active','completed','archived')", name="ck_projects_status"),
    )
    op.create_index("ix_projects_org_status", "projects", ["organization_id", "status"])
    op.create_index("ix_projects_org_lead", "projects", ["organization_id", "lead_id"])
    op.create_index("ix_projects_org_department", "projects", ["organization_id", "department_id"])

    op.add_column("tasks", sa.Column("project_id", pg.UUID(as_uuid=True)))
    op.create_foreign_key("fk_tasks_project", "tasks", "projects", ["organization_id", "project_id"],
                          ["organization_id", "id"], ondelete="RESTRICT")
    op.create_index("ix_tasks_org_project", "tasks", ["organization_id", "project_id"])


def downgrade() -> None:
    op.drop_index("ix_tasks_org_project", table_name="tasks")
    op.drop_constraint("fk_tasks_project", "tasks", type_="foreignkey")
    op.drop_column("tasks", "project_id")
    op.drop_table("projects")
