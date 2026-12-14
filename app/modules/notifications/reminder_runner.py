"""Планувальник гнучких нагадувань. Розклад завдання береться з його плашок, інакше з налаштувань організації, інакше стандартний."""
import datetime as dt

from sqlalchemy import or_, select

from app.models import Organization, Task
from app.models.base import utcnow
from app.modules.notifications import reminder_rules as rr
from app.modules.notifications import service as notif
from app.modules.tasks import rules


async def run_reminders(session_factory, now: dt.datetime | None = None) -> int:
    """Кожен крок спрацьовує один раз; пропущені кроки (завдання створене пізно, нагадування змінено) не надсилаються.
    next_reminder_at каже, коли до завдання вертатися: тих, чий час ще не настав, запит не бачить. Повертає кількість кроків."""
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
            plates, _ = rr.effective_plates(t.reminder_rules, org_settings[org])
            steps = rr.build_schedule(t.deadline, rr.flatten(plates))
            idx = rr.due_index(now, steps, t.reminder_step)
            if idx is None:
                t.next_reminder_at = rr.next_at(steps, t.reminder_step)
                continue
            step = steps[idx]
            people = await notif.task_people(s, org, t)
            recipients = rr.pick_recipients(step.to, step.overdue, t.status == "in_review", people.assignees, people.confirmer)
            key = f"reminder:{t.id}:{step.name}:{int(t.deadline.timestamp())}"
            event = "task.overdue" if step.overdue else "task.deadline_reminder"
            await notif.emit_task_event(s, org, event, t, recipients=recipients, step=step.name, dedup_key=key)
            if step.overdue and t.priority == "critical":
                esc = {people.dept_head} - {None}
                if step.after_index >= 1:
                    esc |= await notif.owner_ids(s, org)
                await notif.emit_task_event(s, org, event, t, recipients=esc - recipients, step=step.name, dedup_key=key + ":esc")
                if step.after_index == 0:
                    # подія для зовнішньої телефонії/бота: дзвінок виконавцю. Самого дзвінка OMS не робить.
                    await notif.emit_task_event(s, org, "task.call_requested", t, recipients=set(people.assignees) or {people.confirmer},
                                                step=step.name, channels=("webhook",), dedup_key=key + ":call")
            t.reminder_step = idx + 1
            t.next_reminder_at = rr.next_at(steps, idx + 1)
            done += 1
        await s.commit()
    return done
