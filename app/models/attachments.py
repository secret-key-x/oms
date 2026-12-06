import datetime as dt
import uuid

from sqlalchemy import BigInteger, DateTime, ForeignKeyConstraint, Index, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, org_fk, pk, utcnow

_USER = ["users.organization_id", "users.id"]


class TaskAttachment(Base):
    """Файл, доданий до завдання. Сам файл лежить на диску за storage_key (випадковий ключ), у БД лише метадані."""

    __tablename__ = "task_attachments"
    __table_args__ = (
        ForeignKeyConstraint(["organization_id", "task_id"], ["tasks.organization_id", "tasks.id"],
                             name="fk_task_attachments_task", ondelete="CASCADE"),
        ForeignKeyConstraint(["organization_id", "uploaded_by"], _USER, name="fk_task_attachments_user", ondelete="RESTRICT"),
        UniqueConstraint("storage_key", name="uq_task_attachments_key"),
        Index("ix_task_attachments_task", "organization_id", "task_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = pk()
    organization_id: Mapped[uuid.UUID] = org_fk()
    task_id: Mapped[uuid.UUID] = mapped_column()
    uploaded_by: Mapped[uuid.UUID] = mapped_column()
    filename: Mapped[str] = mapped_column(String(255))
    content_type: Mapped[str] = mapped_column(String(100))
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    sha256: Mapped[str] = mapped_column(String(64))
    storage_key: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
