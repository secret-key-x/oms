"""Фонові перевірки: нагадування про дедлайни з ескалацією, дні народження, прибирання старих даних."""
import datetime as dt
import logging
from zoneinfo import ZoneInfo

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError

from app.models import (
    Department, DepartmentMembership, IdempotencyKey, InboundEvent, Notification, OneTimeCode, Organization, PushDelivery,
    Task, TaskAssignment, TelegramAccount, User, WebSession, WebhookDelivery,
)
from app.models.base import utcnow
from app.modules.birthdays.settings import parse_settings
from app.modules.dashboard import calendar_utils as cu
from app.modules.notifications import reminders
from app.modules.notifications import service as notif
from app.modules.tasks import rules

log = logging.getLogger("oms.scheduler")


async def _legacy_run_reminders(session_factory, now: dt.datetime | None = None) -> int:
    """Кожне завдання проходить кроки r24, r2, overdue, overdue_repeat по одному разу. Повертає кількість кроків."""
    now = now or utcnow()
    done = 0
    async with session_factory() as s:
        tasks = list((await s.execute(
            select(Task).where(Task.deadline.is_not(None), Task.status.not_in(rules.FINAL),
                               Task.reminder_step < reminders.LAST_STEP, Task.deadline <= now + dt.timedelta(hours=24))
            .order_by(Task.deadline).limit(200).with_for_update(skip_locked=True))).scalars())
        for t in tasks:
            due = reminders.due_step(now, t.deadline)
            if due is None or due[0] <= t.reminder_step:
                continue
            number, name = due
            org = t.organization_id
            people = await notif.task_people(s, org, t)
            overdue = name in ("overdue", "overdue_repeat")
            if t.status == "in_review":
                recipients = {people.confirmer}  # виконавець уже здав, чекаємо на перевірку
            else:
                recipients = set(people.assignees) or {people.confirmer}
                if overdue:
                    recipients |= {people.confirmer}
            key = f"reminder:{t.id}:{name}:{int(t.deadline.timestamp())}"
            event = "task.overdue" if overdue else "task.deadline_reminder"
            await notif.emit_task_event(s, org, event, t, recipients=recipients, step=name, dedup_key=key)
            if overdue and t.priority == "critical":
                esc = {people.dept_head} - {None}
                if name == "overdue_repeat":
                    esc |= await notif.owner_ids(s, org)
                await notif.emit_task_event(s, org, event, t, recipients=esc - recipients, step=name,
                                            dedup_key=key + ":esc")
                if name == "overdue":
                    # подія для зовнішньої телефонії/бота: дзвінок виконавцю. Самого дзвінка OMS не робить.
                    await notif.emit_task_event(s, org, "task.call_requested", t, recipients=set(people.assignees) or {people.confirmer},
                                                step=name, channels=("webhook",), dedup_key=key + ":call")
            t.reminder_step = number
            done += 1
        await s.commit()
    return done


async def run_birthdays(session_factory, now: dt.datetime | None = None) -> int:
    """Створює системні завдання «Привітати з днем народження» для Голови організації. Без дублів: ключ у tasks.system_key."""
    now = now or utcnow()
    created = 0
    async with session_factory() as s:
        for org in (await s.execute(select(Organization))).scalars().all():
            cfg = parse_settings((org.settings or {}).get("birthdays"))
            if not cfg["enabled"]:
                continue
            local = now.astimezone(ZoneInfo(org.timezone))
            if local.hour < cfg["hour"] or (org.settings or {}).get("birthdays_last_run") == local.date().isoformat():
                continue
            target = local.date() + dt.timedelta(days=cfg["days_before"])
            owners = sorted(await notif.owner_ids(s, org.id), key=str)
            if owners:
                people = (await s.execute(
                    select(User, TelegramAccount.username, Department.name)
                    .outerjoin(TelegramAccount, (TelegramAccount.organization_id == User.organization_id) & (TelegramAccount.user_id == User.id))
                    .outerjoin(DepartmentMembership, (DepartmentMembership.organization_id == User.organization_id) & (DepartmentMembership.user_id == User.id))
                    .outerjoin(Department, (Department.organization_id == DepartmentMembership.organization_id) & (Department.id == DepartmentMembership.department_id))
                    .where(User.organization_id == org.id, User.is_active.is_(True), User.birth_date.is_not(None)))).all()
                for user, username, dept in people:
                    if cu.birthday_key(user.birth_date, target.year) != (target.month, target.day):
                        continue
                    if await _create_birthday_task(s, org, owners, user, username, dept, target, now):
                        created += 1
            org.settings = {**(org.settings or {}), "birthdays_last_run": local.date().isoformat()}
        await s.commit()
    return created


async def _create_birthday_task(s, org, owners, user, username, dept, target: dt.date, now) -> bool:
    tz = ZoneInfo(org.timezone)
    deadline = dt.datetime(target.year, target.month, target.day, 23, 59, tzinfo=tz).astimezone(dt.timezone.utc)
    name = f"{user.first_name} {user.last_name}"
    lines = [f"Telegram: @{username}" if username else "Telegram: не вказано"]
    if dept:
        lines.append(f"Відділ: {dept}")
    if user.group_name:
        lines.append(f"Група: {user.group_name}")
    lines.append(f"Дата народження: {user.birth_date.strftime('%d.%m.%Y')}")
    key = f"birthday:{user.id}:{target.year}"
    task = Task(organization_id=org.id, title=f"Привітати з днем народження: {name}", description="\n".join(lines),
                status="in_progress", priority="normal", deadline=deadline, author_id=owners[0], curator_id=None,
                requires_report=False, system_key=key, reminder_step=1)  # перше нагадування (за 24 год) пропускаємо
    try:
        async with s.begin_nested():
            s.add(task)
            await s.flush()
    except IntegrityError:
        return False  # завдання за цей день уже є
    for uid in owners:
        s.add(TaskAssignment(organization_id=org.id, task_id=task.id, user_id=uid, status="accepted", assigned_by=owners[0]))
    await s.flush()
    await notif.emit_task_event(s, org.id, "birthday.today", task, recipients=set(owners), dedup_key=key, subject=name)
    return True


async def run_cleanup(session_factory, now: dt.datetime | None = None) -> None:
    now = now or utcnow()
    async with session_factory() as s:
        await s.execute(delete(Notification).where(Notification.read_at.is_not(None), Notification.read_at < now - dt.timedelta(days=90)))
        await s.execute(delete(WebhookDelivery).where(WebhookDelivery.status == "delivered", WebhookDelivery.created_at < now - dt.timedelta(days=30)))
        await s.execute(delete(WebhookDelivery).where(WebhookDelivery.status == "failed", WebhookDelivery.created_at < now - dt.timedelta(days=90)))
        await s.execute(delete(InboundEvent).where(InboundEvent.status.in_(("processed", "ignored")), InboundEvent.received_at < now - dt.timedelta(days=30)))
        await s.execute(delete(InboundEvent).where(InboundEvent.status == "failed", InboundEvent.received_at < now - dt.timedelta(days=90)))
        await s.execute(delete(PushDelivery).where(PushDelivery.created_at < now - dt.timedelta(days=7)))
        await s.execute(delete(WebSession).where(WebSession.expires_at < now))
        await s.execute(delete(OneTimeCode).where(OneTimeCode.expires_at < now - dt.timedelta(days=1)))
        await s.execute(delete(IdempotencyKey).where(IdempotencyKey.created_at < now - dt.timedelta(days=2)))
        await s.commit()


# >>> reminders-flex:run
from sqlalchemy import or_


async def run_reminders(session_factory, now: dt.datetime | None = None) -> int:
    """Гнучкі нагадування. Розклад завдання береться з його власних правил, інакше з правил організації, інакше стандартний.
    Кожен крок спрацьовує один раз; пропущені кроки (завдання створене пізно, правила змінено) не надсилаються.
    next_reminder_at каже, коли до завдання вертатися: тих, чий час ще не настав, запит не бачить."""
    now = now or utcnow()
    done = 0
    org_settings: dict = {}
    async with session_factory() as s:
        tasks = list((await s.execute(
            select(Task).where(Task.deadline.is_not(None), Task.status.not_in(rules.FINAL),
                               or_(Task.next_reminder_at.is_(None), Task.next_reminder_at <= now))
            .order_by(Task.deadline).limit(200).with_for_update(skip_locked=True))).scalars())
        for t in tasks:
            org = t.organization_id
            if org not in org_settings:
                org_settings[org] = (await s.execute(select(Organization.settings).where(Organization.id == org))).scalar_one_or_none() or {}
            plan, _ = reminders.effective_rules(t.reminder_rules, org_settings[org])
            steps = reminders.build_schedule(t.deadline, plan)
            idx = reminders.due_index(now, steps, t.reminder_step)
            if idx is None:
                t.next_reminder_at = reminders.next_at(steps, t.reminder_step)
                continue
            step = steps[idx]
            people = await notif.task_people(s, org, t)
            recipients = reminders.pick_recipients(step.to, step.overdue, t.status == "in_review", people.assignees, people.confirmer)
            key = f"reminder:{t.id}:{step.name}:{int(t.deadline.timestamp())}"
            event = "task.overdue" if step.overdue else "task.deadline_reminder"
            await notif.emit_task_event(s, org, event, t, recipients=recipients, step=step.name, dedup_key=key)
            if step.overdue and t.priority == "critical":
                esc = {people.dept_head} - {None}
                if step.after_index >= 1:
                    esc |= await notif.owner_ids(s, org)
                await notif.emit_task_event(s, org, event, t, recipients=esc - recipients, step=step.name,
                                            dedup_key=key + ":esc")
                if step.after_index == 0:
                    # подія для зовнішньої телефонії/бота: дзвінок виконавцю. Самого дзвінка OMS не робить.
                    await notif.emit_task_event(s, org, "task.call_requested", t, recipients=set(people.assignees) or {people.confirmer},
                                                step=step.name, channels=("webhook",), dedup_key=key + ":call")
            t.reminder_step = idx + 1
            t.next_reminder_at = reminders.next_at(steps, idx + 1)
            done += 1
        await s.commit()
    return done
# <<< reminders-flex:run
