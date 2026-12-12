import datetime as dt
import uuid

from sqlalchemy import (
    Boolean, CheckConstraint, DateTime, ForeignKeyConstraint, Index, SmallInteger, String, Text, UniqueConstraint, text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, org_fk, pk, utcnow

_USER = ["users.organization_id", "users.id"]


class Task(Base, TimestampMixin):
    """Завдання. Підзавдання це теж завдання з parent_task_id (глибина 1)."""

    __tablename__ = "tasks"
    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_tasks_org_id"),
        UniqueConstraint("organization_id", "system_key", name="uq_tasks_org_system_key"),
        Index("ix_tasks_reminders", "next_reminder_at",
              postgresql_where=text("deadline IS NOT NULL AND status NOT IN ('done', 'cancelled')")),
        ForeignKeyConstraint(["organization_id", "author_id"], _USER, name="fk_tasks_author", ondelete="RESTRICT"),
        ForeignKeyConstraint(["organization_id", "curator_id"], _USER, name="fk_tasks_curator", ondelete="RESTRICT"),
        ForeignKeyConstraint(["organization_id", "department_id"], ["departments.organization_id", "departments.id"],
                             name="fk_tasks_department", ondelete="RESTRICT"),
        ForeignKeyConstraint(["organization_id", "parent_task_id"], ["tasks.organization_id", "tasks.id"],
                             name="fk_tasks_parent", ondelete="CASCADE"),
        ForeignKeyConstraint(["organization_id", "project_id"], ["projects.organization_id", "projects.id"],
                             name="fk_tasks_project", ondelete="RESTRICT"),
        Index("ix_tasks_org_project", "organization_id", "project_id"),
# >>> dept-assignee:args
        ForeignKeyConstraint(["organization_id", "delegated_department_id"], ["departments.organization_id", "departments.id"],
                             name="fk_tasks_delegated_department", ondelete="RESTRICT"),
        Index("ix_tasks_org_delegated", "organization_id", "delegated_department_id"),
# <<< dept-assignee:args
        CheckConstraint("status in ('created','pending_acceptance','in_progress','needs_help','in_review','done','cancelled')",
                        name="ck_tasks_status"),
        CheckConstraint("priority in ('low','normal','high','critical')", name="ck_tasks_priority"),
        CheckConstraint("parent_task_id IS NULL OR parent_task_id <> id", name="ck_tasks_not_own_parent"),
        Index("ix_tasks_org_status", "organization_id", "status"),
        Index("ix_tasks_org_deadline", "organization_id", "deadline"),
        Index("ix_tasks_org_department", "organization_id", "department_id"),
        Index("ix_tasks_org_parent", "organization_id", "parent_task_id"),
        Index("ix_tasks_org_author", "organization_id", "author_id"),
        Index("ix_tasks_org_curator", "organization_id", "curator_id"),
        Index("ix_tasks_org_created", "organization_id", "created_at"),
        Index("ix_tasks_org_completed", "organization_id", "completed_at", postgresql_where=text("completed_at IS NOT NULL")),
    )

    id: Mapped[uuid.UUID] = pk()
    organization_id: Mapped[uuid.UUID] = org_fk()
    parent_task_id: Mapped[uuid.UUID | None] = mapped_column()
    project_id: Mapped[uuid.UUID | None] = mapped_column()
# >>> dept-assignee:column
    delegated_department_id: Mapped[uuid.UUID | None] = mapped_column()  # відділ, якому доручено призначити виконавця
# <<< dept-assignee:column
    title: Mapped[str] = mapped_column(String(300))
    description: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(24), default="created", server_default="created")
    priority: Mapped[str] = mapped_column(String(12), default="normal", server_default="normal")
    deadline: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    author_id: Mapped[uuid.UUID] = mapped_column()
    curator_id: Mapped[uuid.UUID | None] = mapped_column()
    department_id: Mapped[uuid.UUID | None] = mapped_column()
    requires_report: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    completed_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    system_key: Mapped[str | None] = mapped_column(String(160))  # ключ системного завдання (дедуплікація), напр. birthday:<user>:<рік>
    reminder_step: Mapped[int] = mapped_column(SmallInteger, default=0, server_default=text("0"))  # останній надісланий крок нагадування
# >>> reminders-flex:columns
    reminder_rules: Mapped[list | None] = mapped_column(JSONB(none_as_null=True))  # власні правила нагадувань; NULL означає «як в організації», [] без нагадувань
    next_reminder_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))  # коли планувальник має глянути на завдання; NULL означає «перерахувати»
# <<< reminders-flex:columns


class TaskAssignment(Base):
    __tablename__ = "task_assignments"
    __table_args__ = (
        ForeignKeyConstraint(["organization_id", "task_id"], ["tasks.organization_id", "tasks.id"],
                             name="fk_task_assignments_task", ondelete="CASCADE"),
        ForeignKeyConstraint(["organization_id", "user_id"], _USER, name="fk_task_assignments_user", ondelete="RESTRICT"),
        UniqueConstraint("task_id", "user_id", name="uq_task_assignments_task_user"),
        CheckConstraint("status in ('pending','accepted','declined')", name="ck_task_assignments_status"),
        Index("ix_task_assignments_user", "organization_id", "user_id", "status"),
    )

    id: Mapped[uuid.UUID] = pk()
    organization_id: Mapped[uuid.UUID] = org_fk()
    task_id: Mapped[uuid.UUID] = mapped_column()
    user_id: Mapped[uuid.UUID] = mapped_column()
    status: Mapped[str] = mapped_column(String(12), default="pending", server_default="pending")
    decline_reason: Mapped[str | None] = mapped_column(Text)
    assigned_by: Mapped[uuid.UUID | None] = mapped_column()  # без FK: хто призначив, лишається в журналі
    responded_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class TaskComment(Base):
    __tablename__ = "task_comments"
    __table_args__ = (
        ForeignKeyConstraint(["organization_id", "task_id"], ["tasks.organization_id", "tasks.id"],
                             name="fk_task_comments_task", ondelete="CASCADE"),
        ForeignKeyConstraint(["organization_id", "author_id"], _USER, name="fk_task_comments_author", ondelete="RESTRICT"),
        CheckConstraint("kind in ('comment','problem','report','decision')", name="ck_task_comments_kind"),
        Index("ix_task_comments_task", "organization_id", "task_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = pk()
    organization_id: Mapped[uuid.UUID] = org_fk()
    task_id: Mapped[uuid.UUID] = mapped_column()
    author_id: Mapped[uuid.UUID] = mapped_column()
    kind: Mapped[str] = mapped_column(String(12), default="comment", server_default="comment")
    body: Mapped[str] = mapped_column(Text)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
