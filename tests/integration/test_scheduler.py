import datetime as dt
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, update

from app.core.db import SessionLocal
from app.models import Notification, Organization, Task, TaskAssignment, User, WebSession, WebhookDelivery
from app.models.base import utcnow
from app.modules.notifications import scheduler
from app.modules.tasks import service as tasks_service
from tests.integration.test_notifications import events_of
from tests.integration.test_tasks import act, new_task, status_of

FUTURE = "2999-01-01T10:00"
H = lambda n: dt.timedelta(hours=n)
KYIV = ZoneInfo("Europe/Kyiv")


async def set_deadline(db, tid, deadline, step=0):
    await db.execute(update(Task).where(Task.id == tid).values(deadline=deadline, reminder_step=step))
    await db.commit()


async def step_of(db, tid) -> int:
    return (await db.execute(select(Task.reminder_step).where(Task.id == tid))).scalar_one()


async def types_delivered(db) -> list[str]:
    return [p["type"] for p in (await db.execute(select(WebhookDelivery.payload).order_by(WebhookDelivery.created_at))).scalars()]


async def test_reminders_go_through_each_step_exactly_once(client, seed, db):
    org = await seed.org()
    owner, w = await seed.user(org, role="owner"), await seed.user(org, "В", "Виконавець", tg_id=21, username="worker_21")
    tid = await new_task(client, await seed.web_headers(owner), assignee_ids=[str(w.id)], deadline=FUTURE)
    now = utcnow()
    deadline = now + H(1)
    await set_deadline(db, tid, deadline)

    assert await scheduler.run_reminders(SessionLocal, now=now) == 1  # за 1 год: крок «2 години», 24-годинний пропущено
    assert await step_of(db, tid) == 2
    assert await scheduler.run_reminders(SessionLocal, now=now) == 0  # повтору немає
    assert await events_of(db, w.id) == ["task.assigned", "task.deadline_reminder"]
    assert await events_of(db, owner.id) == []

    assert await scheduler.run_reminders(SessionLocal, now=deadline + dt.timedelta(minutes=1)) == 1
    assert await events_of(db, w.id) == ["task.assigned", "task.deadline_reminder", "task.overdue"]
    assert await events_of(db, owner.id) == ["task.overdue"]  # куратор (автор) теж отримує

    assert await scheduler.run_reminders(SessionLocal, now=deadline + H(12) + dt.timedelta(minutes=1)) == 1
    assert await step_of(db, tid) == 4
    for later in (13, 48, 24 * 30):  # після останнього кроку нескінченних повторів немає
        assert await scheduler.run_reminders(SessionLocal, now=deadline + H(later)) == 0
    assert await events_of(db, w.id) == ["task.assigned", "task.deadline_reminder", "task.overdue", "task.overdue"]


async def test_changing_deadline_restarts_reminders_and_notifies(client, seed, db):
    org = await seed.org()
    owner, w = await seed.user(org, role="owner"), await seed.user(org, "В", "Виконавець")
    ho = await seed.web_headers(owner)
    tid = await new_task(client, ho, assignee_ids=[str(w.id)], deadline=FUTURE)
    await set_deadline(db, tid, utcnow() + H(1), step=2)
    r = await client.post(f"/tasks/{tid}/edit", data={"title": "Зустріч", "priority": "normal", "deadline": "2999-02-01T10:00"}, headers=ho)
    assert "msg=task_updated" in r.headers["location"]
    assert await step_of(db, tid) == 0
    assert "task.deadline_changed" in await events_of(db, w.id)


async def test_review_and_closed_tasks(client, seed, db):
    org = await seed.org()
    owner, w = await seed.user(org, role="owner"), await seed.user(org, "В", "Виконавець")
    ho, hw = await seed.web_headers(owner), await seed.web_headers(w)
    tid = await new_task(client, ho, assignee_ids=[str(w.id)], deadline=FUTURE)
    await act(client, hw, tid, "accept")
    await act(client, hw, tid, "submit")  # очікує перевірки
    now = utcnow()
    await set_deadline(db, tid, now - H(1))
    assert await scheduler.run_reminders(SessionLocal, now=now) == 1
    assert await events_of(db, owner.id) == ["task.accepted", "task.overdue", "task.submitted"]  # нагадують тому, хто перевіряє
    assert "task.overdue" not in await events_of(db, w.id)
    await act(client, ho, tid, "approve")
    await set_deadline(db, tid, now - H(30))
    assert await scheduler.run_reminders(SessionLocal, now=now) == 0  # закрите завдання не нагадує


async def test_critical_overdue_escalates_to_head_then_owner_and_requests_call(client, seed, db):
    org = await seed.org()
    d = await seed.dept(org, "Медіа")
    owner = await seed.user(org, role="owner")
    head = await seed.user(org, "Г", "Голова", dept=d, head=True)
    w = await seed.user(org, "В", "Виконавець", dept=d, tg_id=31, username="worker_31")
    await seed.endpoint(org, only_linked=False)
    tid = await new_task(client, await seed.web_headers(head), title="Терміново", priority="critical", assignee_ids=[str(w.id)], deadline=FUTURE)
    now = utcnow()
    await set_deadline(db, tid, now - H(1))

    await scheduler.run_reminders(SessionLocal, now=now)
    assert "task.overdue" in await events_of(db, w.id) and "task.overdue" in await events_of(db, head.id)
    assert await events_of(db, owner.id) == []  # Голова організації на першому кроці ще не сповіщається
    assert "task.call_requested" in await types_delivered(db)  # сигнал для телефонії
    assert "task.call_requested" not in await events_of(db, w.id)  # у дзвіночку цього немає
    calls = (await db.execute(select(func.count()).select_from(WebhookDelivery).where(WebhookDelivery.event == "task.call_requested"))).scalar_one()
    assert calls == 1

    await scheduler.run_reminders(SessionLocal, now=now + H(12) + dt.timedelta(minutes=5))
    assert await events_of(db, owner.id) == ["task.overdue"]  # ескалація на Голову організації
    assert (await db.execute(select(func.count()).select_from(WebhookDelivery).where(WebhookDelivery.event == "task.call_requested"))).scalar_one() == 1


async def make_birthday_person(seed, db, org, today, first="Ім", last="Іменинник", **kw):
    u = await seed.user(org, first, last, **kw)
    await db.execute(update(User).where(User.id == u.id).values(birth_date=dt.date(2000, today.month, today.day)))
    await db.commit()
    return u


def at(day: dt.date, hour: int) -> dt.datetime:
    return dt.datetime(day.year, day.month, day.day, hour, 0, tzinfo=KYIV).astimezone(dt.timezone.utc)


async def test_birthday_task_created_once_for_owner_and_closes_in_one_click(client, seed, db):
    org = await seed.org()
    owner = await seed.user(org, role="owner")
    d = await seed.dept(org, "Медіа")
    today = dt.datetime.now(KYIV).date()
    person = await make_birthday_person(seed, db, org, today, dept=d, username="birthday_boy")
    now = at(today, 12)

    assert await scheduler.run_birthdays(SessionLocal, now=now) == 1
    row = (await db.execute(select(Task.id, Task.title, Task.status, Task.deadline, Task.author_id, Task.system_key))).one()
    assert row.title == "Привітати з днем народження: Ім Іменинник" and row.status == "in_progress"
    assert row.author_id == owner.id and row.system_key == f"birthday:{person.id}:{today.year}"
    assert row.deadline.astimezone(KYIV).strftime("%H:%M") == "23:59"
    desc = (await db.execute(select(Task.description))).scalar_one()
    assert "@birthday_boy" in desc and "Відділ: Медіа" in desc
    assert (await db.execute(select(TaskAssignment.status).where(TaskAssignment.user_id == owner.id))).scalar_one() == "accepted"
    assert await events_of(db, owner.id) == ["birthday.today"]
    body = (await db.execute(select(Notification.body))).scalar_one()
    assert body == "Привітати з днем народження: Ім Іменинник." and "Привітати з днем народження: Привітати" not in body

    assert await scheduler.run_birthdays(SessionLocal, now=now) == 0  # той самий день: нічого
    org_row = (await db.execute(select(Organization))).scalar_one()
    await db.execute(update(Organization).values(settings={}))  # навіть якщо мітку запуску втрачено
    await db.commit()
    assert await scheduler.run_birthdays(SessionLocal, now=now) == 0  # дублів немає завдяки system_key
    assert (await db.execute(select(func.count()).select_from(Task))).scalar_one() == 1

    ho = await seed.web_headers(owner)
    await act(client, ho, row.id, "submit")  # Голова виконавець і підтверджувач: «Виконано» одним кліком
    assert await status_of(db, row.id) == "done"


async def test_birthday_settings_hour_disable_and_days_before(seed, db):
    org = await seed.org()
    await seed.user(org, role="owner")
    today = dt.datetime.now(KYIV).date()
    await make_birthday_person(seed, db, org, today)
    assert await scheduler.run_birthdays(SessionLocal, now=at(today, 5)) == 0  # ще раніше за 07:00
    assert await scheduler.run_birthdays(SessionLocal, now=at(today, 12)) == 1

    await db.execute(update(Organization).values(settings={"birthdays": {"enabled": False}}))
    await db.execute(update(Task).values(system_key="x"))
    await db.commit()
    assert await scheduler.run_birthdays(SessionLocal, now=at(today, 12)) == 0  # вимкнено

    tomorrow = today + dt.timedelta(days=1)
    await db.execute(update(Organization).values(settings={"birthdays": {"enabled": True, "hour": 7, "days_before": 1}}))
    u2 = await make_birthday_person(seed, db, org, tomorrow, "Завтра", "Іменинник")
    assert await scheduler.run_birthdays(SessionLocal, now=at(today, 12)) == 1  # створено за день
    d = (await db.execute(select(Task.deadline).where(Task.system_key == f"birthday:{u2.id}:{tomorrow.year}"))).scalar_one()
    assert d.astimezone(KYIV).date() == tomorrow


async def test_two_birthdays_and_no_owner(seed, db):
    org = await seed.org()
    today = dt.datetime.now(KYIV).date()
    await make_birthday_person(seed, db, org, today, "А", "Перший")
    await make_birthday_person(seed, db, org, today, "Б", "Другий")
    assert await scheduler.run_birthdays(SessionLocal, now=at(today, 12)) == 0  # немає Голови: тихо пропускаємо
    await seed.user(org, role="owner")
    await db.execute(update(Organization).values(settings={}))
    await db.commit()
    assert await scheduler.run_birthdays(SessionLocal, now=at(today, 12)) == 2  # усі іменинники окремими завданнями


async def test_cleanup_removes_only_old_data(seed, db):
    org = await seed.org()
    u = await seed.user(org, "В", "Виконавець")
    now = utcnow()
    for read_at, title in ((now - dt.timedelta(days=100), "old"), (now - dt.timedelta(days=1), "recent"), (None, "unread-old")):
        db.add(Notification(organization_id=org.id, user_id=u.id, event="announcement", title=title, body="b", read_at=read_at,
                            created_at=now - dt.timedelta(days=100)))
    db.add(WebSession(organization_id=org.id, user_id=u.id, token_hash="a" * 64, csrf_token="c", expires_at=now - H(1)))
    db.add(WebSession(organization_id=org.id, user_id=u.id, token_hash="b" * 64, csrf_token="c", expires_at=now + H(1)))
    await db.commit()
    await scheduler.run_cleanup(SessionLocal, now=now)
    assert sorted((await db.execute(select(Notification.title))).scalars()) == ["recent", "unread-old"]
    assert (await db.execute(select(func.count()).select_from(WebSession))).scalar_one() == 1


def test_worker_module_imports():
    import app.worker as worker
    assert callable(worker.main) and callable(worker.delivery_loop) and callable(worker.scheduler_loop)
