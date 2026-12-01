"""Етап 1: організації, користувачі, Telegram, відділи, сесії, ключі, аудит

Revision ID: 0001
Revises:
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

NOW = sa.text("now()")


def _ts(name="created_at", nullable=False, default=True):
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable, server_default=NOW if default else None)


def _org():
    return sa.Column("organization_id", pg.UUID(as_uuid=True), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)


def _user_fk(name):
    return sa.ForeignKeyConstraint(["organization_id", "user_id"], ["users.organization_id", "users.id"],
                                   name=name, ondelete="CASCADE")


def upgrade() -> None:
    op.create_table(
        "organizations",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("slug", sa.String(64), nullable=False),
        sa.Column("timezone", sa.String(64), nullable=False, server_default="Europe/Kyiv"),
        sa.Column("settings", pg.JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        _ts("created_at"), _ts("updated_at"),
        sa.UniqueConstraint("slug", name="uq_organizations_slug"),
    )

    op.create_table(
        "users",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        _org(),
        sa.Column("first_name", sa.String(100), nullable=False),
        sa.Column("last_name", sa.String(100), nullable=False),
        sa.Column("org_role", sa.String(16), nullable=False, server_default="member"),
        sa.Column("email", sa.String(254)),
        sa.Column("password_hash", sa.String(255)),
        sa.Column("birth_date", sa.Date()),
        sa.Column("group_name", sa.String(64)),
        sa.Column("external_id", sa.String(128)),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        _ts("created_at"), _ts("updated_at"),
        sa.UniqueConstraint("organization_id", "id", name="uq_users_org_id"),
        sa.UniqueConstraint("organization_id", "email", name="uq_users_org_email"),
        sa.UniqueConstraint("organization_id", "external_id", name="uq_users_org_external_id"),
        sa.CheckConstraint("org_role in ('owner','member')", name="ck_users_org_role"),
    )
    op.create_index("ix_users_org_active", "users", ["organization_id", "is_active"])
    op.create_index("ix_users_org_updated", "users", ["organization_id", "updated_at"])

    op.create_table(
        "departments",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        _org(),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("description", sa.Text()),
        _ts("created_at"), _ts("updated_at"),
        sa.UniqueConstraint("organization_id", "id", name="uq_departments_org_id"),
        sa.UniqueConstraint("organization_id", "name", name="uq_departments_org_name"),
    )

    op.create_table(
        "department_memberships",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        _org(),
        sa.Column("user_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("department_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("is_head", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        _ts("created_at"), _ts("updated_at"),
        _user_fk("fk_dept_memberships_user"),
        sa.ForeignKeyConstraint(["organization_id", "department_id"], ["departments.organization_id", "departments.id"],
                                name="fk_dept_memberships_department", ondelete="RESTRICT"),
        sa.UniqueConstraint("user_id", name="uq_dept_memberships_user"),
    )
    op.create_index("uq_dept_memberships_one_head", "department_memberships", ["department_id"], unique=True,
                    postgresql_where=sa.text("is_head"))
    op.create_index("ix_dept_memberships_org_dept", "department_memberships", ["organization_id", "department_id"])

    op.create_table(
        "telegram_accounts",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        _org(),
        sa.Column("user_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("telegram_id", sa.BigInteger()),
        sa.Column("username", sa.String(32)),
        sa.Column("status", sa.String(16), nullable=False, server_default="unlinked"),
        sa.Column("source", sa.String(24), nullable=False, server_default="integration_api"),
        sa.Column("linked_at", sa.DateTime(timezone=True)),
        _ts("created_at"), _ts("updated_at"),
        _user_fk("fk_telegram_accounts_user"),
        sa.UniqueConstraint("organization_id", "user_id", name="uq_telegram_accounts_org_user"),
        sa.UniqueConstraint("organization_id", "telegram_id", name="uq_telegram_accounts_org_tgid"),
        sa.CheckConstraint("status in ('unlinked','confirmed')", name="ck_telegram_accounts_status"),
        sa.CheckConstraint("source in ('integration_api','bot','mini_app','web')", name="ck_telegram_accounts_source"),
        sa.CheckConstraint("status <> 'confirmed' OR telegram_id IS NOT NULL", name="ck_telegram_accounts_confirmed_has_id"),
    )
    op.create_index("ix_telegram_accounts_org_username", "telegram_accounts", ["organization_id", "username"])
    op.create_index("ix_telegram_accounts_tgid", "telegram_accounts", ["telegram_id"])

    op.create_table(
        "one_time_codes",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        _org(),
        sa.Column("user_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("purpose", sa.String(16), nullable=False),
        sa.Column("code_hash", sa.String(64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        _user_fk("fk_one_time_codes_user"),
        sa.UniqueConstraint("code_hash", name="uq_one_time_codes_hash"),
        sa.CheckConstraint("purpose in ('link','login')", name="ck_one_time_codes_purpose"),
    )
    op.create_index("ix_one_time_codes_user", "one_time_codes", ["organization_id", "user_id", "purpose"])

    op.create_table(
        "sessions",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        _org(),
        sa.Column("user_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("csrf_token", sa.String(64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        _user_fk("fk_sessions_user"),
        sa.UniqueConstraint("token_hash", name="uq_sessions_token_hash"),
    )
    op.create_index("ix_sessions_user", "sessions", ["user_id"])
    op.create_index("ix_sessions_expires", "sessions", ["expires_at"])

    op.create_table(
        "api_keys",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        _org(),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("key_prefix", sa.String(12), nullable=False),
        sa.Column("key_hash", sa.String(64), nullable=False),
        sa.Column("scopes", pg.ARRAY(sa.String(32)), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_used_at", sa.DateTime(timezone=True)),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("key_hash", name="uq_api_keys_hash"),
    )
    op.create_index("ix_api_keys_org", "api_keys", ["organization_id"])

    op.create_table(
        "audit_logs",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        _org(),
        sa.Column("actor_user_id", pg.UUID(as_uuid=True)),
        sa.Column("api_key_id", pg.UUID(as_uuid=True)),
        sa.Column("action", sa.String(64), nullable=False),
        sa.Column("entity_type", sa.String(32), nullable=False),
        sa.Column("entity_id", pg.UUID(as_uuid=True)),
        sa.Column("diff", pg.JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_audit_logs_org_created", "audit_logs", ["organization_id", "created_at"])
    op.create_index("ix_audit_logs_entity", "audit_logs", ["organization_id", "entity_type", "entity_id"])

    op.create_table(
        "idempotency_keys",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        _org(),
        sa.Column("api_key_id", pg.UUID(as_uuid=True), sa.ForeignKey("api_keys.id", ondelete="CASCADE"), nullable=False),
        sa.Column("key", sa.String(128), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("status_code", sa.Integer(), nullable=False),
        sa.Column("response", pg.JSONB, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("api_key_id", "key", name="uq_idempotency_key"),
    )


def downgrade() -> None:
    for t in ("idempotency_keys", "audit_logs", "api_keys", "sessions", "one_time_codes", "telegram_accounts",
              "department_memberships", "departments", "users", "organizations"):
        op.drop_table(t)
