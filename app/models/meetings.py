import datetime as dt
import uuid

from sqlalchemy import (
    ARRAY, Boolean, CheckConstraint, Date, DateTime, ForeignKeyConstraint, Index, SmallInteger, String, Text,
    UniqueConstraint, text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, org_fk, pk

_USER = ["users.organization_id", "users.id"]


class Meeting(Base, TimestampMixin):
    """Опитування часу (when2meet). kind=team: лише для учасників організації (потрібен вхід).
    kind=public: відкрите за посиланням /m/<token> без входу. Сітка незмінна після створення: слоти зберігаються індексами."""

    __tablename__ = "meetings"
    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_meetings_org_id"),
        UniqueConstraint("token", name="uq_meetings_token"),
        ForeignKeyConstraint(["organization_id", "created_by"], _USER, name="fk_meetings_created_by", ondelete="RESTRICT"),
        ForeignKeyConstraint(["organization_id", "department_id"], ["departments.organization_id", "departments.id"],
                             name="fk_meetings_department", ondelete="RESTRICT"),
        CheckConstraint("kind in ('team','public')", name="ck_meetings_kind"),
        CheckConstraint("status in ('open','closed')", name="ck_meetings_status"),
        Index("ix_meetings_org_status", "organization_id", "status"),
        Index("ix_meetings_org_created", "organization_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = pk()
    organization_id: Mapped[uuid.UUID] = org_fk()
    created_by: Mapped[uuid.UUID] = mapped_column()
    kind: Mapped[str] = mapped_column(String(8))
    title: Mapped[str] = mapped_column(String(200))
    description: Mapped[str | None] = mapped_column(Text)
    dates: Mapped[list[dt.date]] = mapped_column(ARRAY(Date))
    start_minute: Mapped[int] = mapped_column(SmallInteger)
    end_minute: Mapped[int] = mapped_column(SmallInteger)
    step_minutes: Mapped[int] = mapped_column(SmallInteger)
    timezone: Mapped[str] = mapped_column(String(64))
    department_id: Mapped[uuid.UUID | None] = mapped_column()  # аудиторія командного опитування; None означає всю організацію
    token: Mapped[str | None] = mapped_column(String(32))  # лише для публічних
    show_results: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    status: Mapped[str] = mapped_column(String(8), default="open", server_default="open")
    final_start: Mapped[int | None] = mapped_column(SmallInteger)
    final_slots: Mapped[int | None] = mapped_column(SmallInteger)


class MeetingResponse(Base, TimestampMixin):
    """Відповідь: для команди прив'язана до користувача, для публічних до імені (секрет у cookie дозволяє змінити відповідь)."""

    __tablename__ = "meeting_responses"
    __table_args__ = (
        ForeignKeyConstraint(["organization_id", "meeting_id"], ["meetings.organization_id", "meetings.id"],
                             name="fk_meeting_responses_meeting", ondelete="CASCADE"),
        ForeignKeyConstraint(["organization_id", "user_id"], _USER, name="fk_meeting_responses_user", ondelete="CASCADE"),
        UniqueConstraint("meeting_id", "name_key", name="uq_meeting_responses_key"),
        Index("ix_meeting_responses_meeting", "organization_id", "meeting_id"),
    )

    id: Mapped[uuid.UUID] = pk()
    organization_id: Mapped[uuid.UUID] = org_fk()
    meeting_id: Mapped[uuid.UUID] = mapped_column()
    user_id: Mapped[uuid.UUID | None] = mapped_column()
    name: Mapped[str] = mapped_column(String(120))
    name_key: Mapped[str] = mapped_column(String(100))  # user:<id> для команди, n:<ім'я у нижньому регістрі> для публічних
    secret_hash: Mapped[str | None] = mapped_column(String(64))
    slots: Mapped[list] = mapped_column(JSONB, default=list, server_default=text("'[]'::jsonb"))
