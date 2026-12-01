import datetime as dt
import uuid

from sqlalchemy import CheckConstraint, Date, DateTime, ForeignKeyConstraint, Index, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, org_fk, pk

_USER = ["users.organization_id", "users.id"]


class Project(Base, TimestampMixin):
    """Проєкт: контейнер для завдань навколо цілі чи заходу, з Kanban-дошкою за статусами завдань."""

    __tablename__ = "projects"
    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_projects_org_id"),
        ForeignKeyConstraint(["organization_id", "lead_id"], _USER, name="fk_projects_lead", ondelete="RESTRICT"),
        ForeignKeyConstraint(["organization_id", "created_by"], _USER, name="fk_projects_created_by", ondelete="RESTRICT"),
        ForeignKeyConstraint(["organization_id", "department_id"], ["departments.organization_id", "departments.id"],
                             name="fk_projects_department", ondelete="RESTRICT"),
        CheckConstraint("status in ('active','completed','archived')", name="ck_projects_status"),
        Index("ix_projects_org_status", "organization_id", "status"),
        Index("ix_projects_org_lead", "organization_id", "lead_id"),
        Index("ix_projects_org_department", "organization_id", "department_id"),
    )

    id: Mapped[uuid.UUID] = pk()
    organization_id: Mapped[uuid.UUID] = org_fk()
    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[str | None] = mapped_column(Text)
    color: Mapped[str] = mapped_column(String(16), default="violet", server_default="violet")
    status: Mapped[str] = mapped_column(String(12), default="active", server_default="active")
    lead_id: Mapped[uuid.UUID | None] = mapped_column()
    department_id: Mapped[uuid.UUID | None] = mapped_column()
    created_by: Mapped[uuid.UUID] = mapped_column()
    deadline: Mapped[dt.date | None] = mapped_column(Date)
    completed_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
