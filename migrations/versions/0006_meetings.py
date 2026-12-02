"""Етап 8: опитування часу (when2meet)

Revision ID: 0006
Revises: 0005
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

NOW = sa.text("now()")
USER = ["users.organization_id", "users.id"]


def _org():
    return sa.Column("organization_id", pg.UUID(as_uuid=True), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)


def upgrade() -> None:
    op.create_table(
        "meetings",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        _org(),
        sa.Column("created_by", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("description", sa.Text()),
        sa.Column("dates", pg.ARRAY(sa.Date()), nullable=False),
        sa.Column("start_minute", sa.SmallInteger(), nullable=False),
        sa.Column("end_minute", sa.SmallInteger(), nullable=False),
        sa.Column("step_minutes", sa.SmallInteger(), nullable=False),
        sa.Column("timezone", sa.String(64), nullable=False),
        sa.Column("department_id", pg.UUID(as_uuid=True)),
        sa.Column("token", sa.String(32)),
        sa.Column("show_results", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("status", sa.String(8), nullable=False, server_default="open"),
        sa.Column("final_start", sa.SmallInteger()),
        sa.Column("final_slots", sa.SmallInteger()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.UniqueConstraint("organization_id", "id", name="uq_meetings_org_id"),
        sa.UniqueConstraint("token", name="uq_meetings_token"),
        sa.ForeignKeyConstraint(["organization_id", "created_by"], USER, name="fk_meetings_created_by", ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["organization_id", "department_id"], ["departments.organization_id", "departments.id"],
                                name="fk_meetings_department", ondelete="RESTRICT"),
        sa.CheckConstraint("kind in ('team','public')", name="ck_meetings_kind"),
        sa.CheckConstraint("status in ('open','closed')", name="ck_meetings_status"),
    )
    op.create_index("ix_meetings_org_status", "meetings", ["organization_id", "status"])
    op.create_index("ix_meetings_org_created", "meetings", ["organization_id", "created_at"])

    op.create_table(
        "meeting_responses",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        _org(),
        sa.Column("meeting_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", pg.UUID(as_uuid=True)),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("name_key", sa.String(100), nullable=False),
        sa.Column("secret_hash", sa.String(64)),
        sa.Column("slots", pg.JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.ForeignKeyConstraint(["organization_id", "meeting_id"], ["meetings.organization_id", "meetings.id"],
                                name="fk_meeting_responses_meeting", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["organization_id", "user_id"], USER, name="fk_meeting_responses_user", ondelete="CASCADE"),
        sa.UniqueConstraint("meeting_id", "name_key", name="uq_meeting_responses_key"),
    )
    op.create_index("ix_meeting_responses_meeting", "meeting_responses", ["organization_id", "meeting_id"])


def downgrade() -> None:
    op.drop_table("meeting_responses")
    op.drop_table("meetings")
