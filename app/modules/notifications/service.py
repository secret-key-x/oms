import datetime as dt
import uuid
from dataclasses import dataclass
from zoneinfo import ZoneInfo

from sqlalchemy import and_, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import DomainError
from app.models import (
    DepartmentMembership, Notification, NotificationSetting, Organization, Task, TaskAssignment, TelegramAccount,
    User, WebhookDelivery, WebhookEndpoint,
)
from app.models.base import utcnow
from app.modules.audit import service as audit
from app.modules.audit.service import AuditActor, _jsonable
from app.modules.notifications import events
from app.modules.permissions import policy
from app.modules.permissions.policy import Actor
from app.modules.push import service as push_service


@dataclass
class TaskPeople:
    assignees: set  # активні виконавці (очікують або прийняли)
    managers: set  # автор, куратор (також головного завдання) і голова відділу
    confirmer: uuid.UUID  # куратор, а без куратора автор
    dept_head: uuid.UUID | None


async def task_people(session: AsyncSession, org_id: uuid.UUID, task: Task) -> TaskPeople:
    assignees = set((await session.execute(select(TaskAssignment.user_id).where(
        TaskAssignment.organization_id == org_id, TaskAssignment.task_id == task.id,
        TaskAssignment.status != "declined"))).scalars())
    base = task
    if task.parent_task_id:
        base = (await session.execute(select(Task).where(
            Task.organization_id == org_id, Task.id == task.parent_task_id))).scalar_one()
    dept_id = task.department_id or base.department_id
    head = None
    if dept_id:
        head = (await session.execute(select(DepartmentMembership.user_id).where(
            DepartmentMembership.organization_id == org_id, DepartmentMembership.department_id == dept_id,
            DepartmentMembership.is_head.is_(True)))).scalar_one_or_none()
    confirmer = base.curator_id or base.author_id
    managers = {task.author_id, task.curator_id, base.author_id, base.curator_id, head} - {None}
    return TaskPeople(assignees, managers, confirmer, head)


async def owner_ids(session: AsyncSession, org_id: uuid.UUID) -> set:
    return set((await session.execute(select(User.id).where(
        User.organization_id == org_id, User.org_role == "owner", User.is_active.is_(True)))).scalars())


async def _org_info(session: AsyncSession, org_id: uuid.UUID) -> dict:
    cache = session.info.setdefault("org_cache", {})
    if org_id not in cache:
        row = (await session.execute(select(Organization.slug, Organization.timezone).where(
            Organization.id == org_id))).one()
        cache[org_id] = {"slug": row[0], "tz": row[1]}
    return cache[org_id]


def fmt_local(value: dt.datetime | None, tz: str) -> str | None:
    return value.astimezone(ZoneInfo(tz)).strftime("%d.%m.%Y %H:%M") if value else None


def absolute_url(link: str) -> str:
    base = get_settings().public_base_url.rstrip("/")
    return base + link if base else link


async def _active_endpoints(session: AsyncSession, org_id: uuid.UUID, event: str) -> list[WebhookEndpoint]:
    rows = (await session.execute(select(WebhookEndpoint).where(
        WebhookEndpoint.organization_id == org_id, WebhookEndpoint.direction == "out",
        WebhookEndpoint.is_active.is_(True)))).scalars().all()
    return [e for e in rows if not e.events or event in e.events]


async def emit(
    session: AsyncSession, org_id: uuid.UUID, event: str, recipients: set, *, title: str, text: str,
    link: str | None, data: dict, dedup_key: str | None = None, channels: tuple = ("in_app", "webhook"),
) -> int:
    """Розсилка події: внутрішнє сповіщення + webhook-доставка для кожного одержувача.
    Пише в ту саму транзакцію, що й зміна, тож подія не загубиться при збої (outbox)."""
    if not recipients:
        return 0
    org = await _org_info(session, org_id)
    rows = (await session.execute(
        select(User.id, User.first_name, User.last_name, TelegramAccount.telegram_id, TelegramAccount.username,
               TelegramAccount.status, NotificationSetting.bot_enabled)
        .outerjoin(TelegramAccount, and_(TelegramAccount.organization_id == User.organization_id,
                                         TelegramAccount.user_id == User.id))
        .outerjoin(NotificationSetting, and_(NotificationSetting.organization_id == User.organization_id,
                                             NotificationSetting.user_id == User.id))
        .where(User.organization_id == org_id, User.id.in_(recipients), User.is_active.is_(True)))).all()
    endpoints = await _active_endpoints(session, org_id, event) if "webhook" in channels else []
    push_targets: dict = {}
    now, created = utcnow(), 0
    data = _jsonable(data)
    for r in rows:
        event_id = (uuid.uuid5(uuid.NAMESPACE_URL, f"oms:{org_id}:{r.id}:{event}:{dedup_key}")
                    if dedup_key else uuid.uuid4())
        if "in_app" in channels:
            res = await session.execute(
                pg_insert(Notification).values(
                    id=event_id, organization_id=org_id, user_id=r.id, event=event, title=title[:200], body=text,
                    link=link, payload=data, dedup_key=dedup_key, created_at=now)
                .on_conflict_do_nothing(constraint="uq_notifications_dedup").returning(Notification.id))
            if res.first() is None:
                continue  # таке саме сповіщення вже було: дублікат
        if "in_app" in channels:
            push_targets[r.id] = event_id
        linked = r.status == "confirmed" and r.telegram_id is not None
        bot_ok = r.bot_enabled is not False
        recipient = {"user_id": str(r.id), "name": f"{r.first_name} {r.last_name}", "telegram_id": r.telegram_id if linked else None,
                     "telegram_username": r.username, "telegram_linked": linked}
        for ep in endpoints:
            if ep.only_linked and not (linked and bot_ok):
                continue
            payload = events.build_payload(
                event_id=event_id, event=event, created_at=now, org={"id": str(org_id), "slug": org["slug"]},
                recipient=recipient, title=title, text=text, url=absolute_url(link or "/"), data=data)
            await session.execute(
                pg_insert(WebhookDelivery).values(
                    id=uuid.uuid4(), organization_id=org_id, endpoint_id=ep.id, event=event, event_id=event_id,
                    payload=payload, status="pending", attempts=0, next_attempt_at=now, created_at=now)
                .on_conflict_do_nothing(constraint="uq_webhook_deliveries_event"))
        created += 1
    if push_targets:  # Web Push лише для тих, хто справді отримав внутрішнє сповіщення
        await push_service.enqueue(session, org_id, push_targets, title, text, link)
    return created


async def emit_task_event(
    session: AsyncSession, org_id: uuid.UUID, event: str, task: Task, *, recipients: set, actor_id: uuid.UUID | None = None,
    note: str | None = None, step: str | None = None, channels: tuple = ("in_app", "webhook"),
    dedup_key: str | None = None, subject: str | None = None,
) -> int:
    if actor_id is not None:
        recipients = recipients - {actor_id}  # про власні дії людину не сповіщаємо
    recipients = {r for r in recipients if r}
    if not recipients:
        return 0
    org = await _org_info(session, org_id)
    actor_name = None
    if actor_id:
        a = (await session.execute(select(User.first_name, User.last_name).where(
            User.organization_id == org_id, User.id == actor_id))).first()
        actor_name = f"{a[1]} {a[0]}" if a else None
    deadline = fmt_local(task.deadline, org["tz"])
    title, text = events.render_message(event, title=subject or task.title, actor=actor_name, note=note, deadline=deadline, step=step)
    link = f"/tasks/{task.id}"
    data = {
        "task": {"id": str(task.id), "title": task.title, "status": task.status, "priority": task.priority,
                 "deadline": task.deadline.isoformat() if task.deadline else None, "url": absolute_url(link),
                 "parent_task_id": str(task.parent_task_id) if task.parent_task_id else None},
        "actor": {"user_id": str(actor_id), "name": actor_name} if actor_id else None,
        "note": note, "step": step,
    }
    return await emit(session, org_id, event, recipients, title=title, text=text, link=link, data=data,
                      dedup_key=dedup_key, channels=channels)


# ---------------- внутрішні сповіщення ----------------
async def unread_count(session: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID) -> int:
    return (await session.execute(select(func.count()).select_from(Notification).where(
        Notification.organization_id == org_id, Notification.user_id == user_id,
        Notification.read_at.is_(None)))).scalar_one()


async def list_notifications(session: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID, limit: int, offset: int):
    base = select(Notification).where(Notification.organization_id == org_id, Notification.user_id == user_id)
    total = (await session.execute(select(func.count()).select_from(base.subquery()))).scalar_one()
    rows = list((await session.execute(base.order_by(Notification.created_at.desc()).limit(limit).offset(offset))).scalars())
    return rows, total


async def open_notification(session: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID, notification_id: uuid.UUID) -> Notification:
    n = (await session.execute(select(Notification).where(
        Notification.organization_id == org_id, Notification.user_id == user_id,
        Notification.id == notification_id))).scalar_one_or_none()
    if n is None:
        raise DomainError("not_found", 404)  # чуже сповіщення відкрити не можна
    if n.read_at is None:
        n.read_at = utcnow()
    return n


async def mark_all_read(session: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID) -> None:
    await session.execute(update(Notification).where(
        Notification.organization_id == org_id, Notification.user_id == user_id,
        Notification.read_at.is_(None)).values(read_at=utcnow()))


async def get_bot_enabled(session: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID) -> bool:
    v = (await session.execute(select(NotificationSetting.bot_enabled).where(
        NotificationSetting.organization_id == org_id, NotificationSetting.user_id == user_id))).scalar_one_or_none()
    return v is not False


async def set_bot_enabled(session: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID, enabled: bool) -> None:
    row = (await session.execute(select(NotificationSetting).where(
        NotificationSetting.organization_id == org_id, NotificationSetting.user_id == user_id))).scalar_one_or_none()
    if row is None:
        session.add(NotificationSetting(organization_id=org_id, user_id=user_id, bot_enabled=enabled))
    else:
        row.bot_enabled = enabled


# ---------------- оголошення керівництва ----------------
async def send_announcement(
    session: AsyncSession, org_id: uuid.UUID, actor: Actor, title: str, text: str, department_id: uuid.UUID | None,
    audit_actor: AuditActor,
) -> int:
    if not policy.can_send_announcement(actor, department_id):
        raise DomainError("forbidden", 403)
    title, text = " ".join((title or "").split()), (text or "").strip()
    if not title or not text or len(title) > 120 or len(text) > events.MAX_TEXT:
        raise DomainError("announcement_invalid")
    stmt = select(User.id).where(User.organization_id == org_id, User.is_active.is_(True), User.id != actor.user_id)
    if department_id is not None:
        stmt = stmt.join(DepartmentMembership, and_(
            DepartmentMembership.organization_id == User.organization_id, DepartmentMembership.user_id == User.id)
        ).where(DepartmentMembership.department_id == department_id)
    recipients = set((await session.execute(stmt)).scalars())
    t, body = events.render_message("announcement", title=title, note=text)
    n = await emit(session, org_id, "announcement", recipients, title=t, text=body, link="/notifications",
                   data={"department_id": str(department_id) if department_id else None,
                         "actor": {"user_id": str(actor.user_id)}})
    audit.record(session, org_id, "announcement.sent", "organization", org_id, audit_actor,
                 {"title": title, "department_id": department_id, "recipients": n})
    return n
