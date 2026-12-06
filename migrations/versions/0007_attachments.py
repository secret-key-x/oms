"""Етап 9: вкладення до завдань

Revision ID: 0007
Revises: 0006
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None

USER = ["users.organization_id", "users.id"]


def upgrade() -> None:
    op.create_table(
        "task_attachments",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column("organization_id", pg.UUID(as_uuid=True), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("task_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("uploaded_by", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("filename", sa.String(255), nullable=False),
        sa.Column("content_type", sa.String(100), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("storage_key", sa.String(200), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["organization_id", "task_id"], ["tasks.organization_id", "tasks.id"],
                                name="fk_task_attachments_task", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["organization_id", "uploaded_by"], USER, name="fk_task_attachments_user", ondelete="RESTRICT"),
        sa.UniqueConstraint("storage_key", name="uq_task_attachments_key"),
    )
    op.create_index("ix_task_attachments_task", "task_attachments", ["organization_id", "task_id", "created_at"])


def downgrade() -> None:
    op.drop_table("task_attachments")
