"""Етап 3: завдання, виконавці, коментарі

Revision ID: 0002
Revises: 0001
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

NOW = sa.text("now()")
USER = ["users.organization_id", "users.id"]


def _org():
    return sa.Column("organization_id", pg.UUID(as_uuid=True), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)


def upgrade() -> None:
    op.create_table(
        "tasks",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        _org(),
        sa.Column("parent_task_id", pg.UUID(as_uuid=True)),
        sa.Column("title", sa.String(300), nullable=False),
        sa.Column("description", sa.Text()),
        sa.Column("status", sa.String(24), nullable=False, server_default="created"),
        sa.Column("priority", sa.String(12), nullable=False, server_default="normal"),
        sa.Column("deadline", sa.DateTime(timezone=True)),
        sa.Column("author_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("curator_id", pg.UUID(as_uuid=True)),
        sa.Column("department_id", pg.UUID(as_uuid=True)),
        sa.Column("requires_report", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.UniqueConstraint("organization_id", "id", name="uq_tasks_org_id"),
        sa.ForeignKeyConstraint(["organization_id", "author_id"], USER, name="fk_tasks_author", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["organization_id", "curator_id"], USER, name="fk_tasks_curator", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["organization_id", "department_id"], ["departments.organization_id", "departments.id"],
                                name="fk_tasks_department", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["organization_id", "parent_task_id"], ["tasks.organization_id", "tasks.id"],
                                name="fk_tasks_parent", ondelete="CASCADE"),
        sa.CheckConstraint("status in ('created','pending_acceptance','in_progress','needs_help','in_review','done','cancelled')",
                           name="ck_tasks_status"),
        sa.CheckConstraint("priority in ('low','normal','high','critical')", name="ck_tasks_priority"),
        sa.CheckConstraint("parent_task_id IS NULL OR parent_task_id <> id", name="ck_tasks_not_own_parent"),
    )
    for name, cols in (
        ("ix_tasks_org_status", ["organization_id", "status"]),
        ("ix_tasks_org_deadline", ["organization_id", "deadline"]),
        ("ix_tasks_org_department", ["organization_id", "department_id"]),
        ("ix_tasks_org_parent", ["organization_id", "parent_task_id"]),
        ("ix_tasks_org_author", ["organization_id", "author_id"]),
        ("ix_tasks_org_curator", ["organization_id", "curator_id"]),
    ):
        op.create_index(name, "tasks", cols)

    op.create_table(
        "task_assignments",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        _org(),
        sa.Column("task_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("status", sa.String(12), nullable=False, server_default="pending"),
        sa.Column("decline_reason", sa.Text()),
        sa.Column("assigned_by", pg.UUID(as_uuid=True)),
        sa.Column("responded_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["organization_id", "task_id"], ["tasks.organization_id", "tasks.id"],
                                name="fk_task_assignments_task", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["organization_id", "user_id"], USER, name="fk_task_assignments_user", ondelete="RESTRICT"),
        sa.UniqueConstraint("task_id", "user_id", name="uq_task_assignments_task_user"),
        sa.CheckConstraint("status in ('pending','accepted','declined')", name="ck_task_assignments_status"),
    )
    op.create_index("ix_task_assignments_user", "task_assignments", ["organization_id", "user_id", "status"])

    op.create_table(
        "task_comments",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        _org(),
        sa.Column("task_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("author_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("kind", sa.String(12), nullable=False, server_default="comment"),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["organization_id", "task_id"], ["tasks.organization_id", "tasks.id"],
                                name="fk_task_comments_task", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["organization_id", "author_id"], USER, name="fk_task_comments_author", ondelete="RESTRICT"),
        sa.CheckConstraint("kind in ('comment','problem','report','decision')", name="ck_task_comments_kind"),
    )
    op.create_index("ix_task_comments_task", "task_comments", ["organization_id", "task_id", "created_at"])


def downgrade() -> None:
    for t in ("task_comments", "task_assignments", "tasks"):
        op.drop_table(t)
