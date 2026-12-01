import uuid

from sqlalchemy import Boolean, ForeignKeyConstraint, Index, String, Text, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, org_fk, pk


class Department(Base, TimestampMixin):
    __tablename__ = "departments"
    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_departments_org_id"),
        UniqueConstraint("organization_id", "name", name="uq_departments_org_name"),
    )

    id: Mapped[uuid.UUID] = pk()
    organization_id: Mapped[uuid.UUID] = org_fk()
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str | None] = mapped_column(Text)


class DepartmentMembership(Base, TimestampMixin):
    """Єдине джерело правди про відділ людини і про голову відділу (is_head)."""

    __tablename__ = "department_memberships"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "user_id"], ["users.organization_id", "users.id"],
            name="fk_dept_memberships_user", ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "department_id"], ["departments.organization_id", "departments.id"],
            name="fk_dept_memberships_department", ondelete="RESTRICT",
        ),
        UniqueConstraint("user_id", name="uq_dept_memberships_user"),  # один основний відділ
        Index(
            "uq_dept_memberships_one_head", "department_id", unique=True,
            postgresql_where=text("is_head"),
        ),
        Index("ix_dept_memberships_org_dept", "organization_id", "department_id"),
    )

    id: Mapped[uuid.UUID] = pk()
    organization_id: Mapped[uuid.UUID] = org_fk()
    user_id: Mapped[uuid.UUID] = mapped_column()
    department_id: Mapped[uuid.UUID] = mapped_column()
    is_head: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
