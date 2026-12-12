import datetime as dt

from sqlalchemy import select, update

from app.core.db import SessionLocal
from app.models import Notification, Task
from app.models.base import utcnow
from app.modules.notifications import scheduler
from tests.integration.test_notifications import events_of
from tests.integration.test_tasks import new_task

FUTURE = "2999-01-01T10:00"
M = lambda n: dt.timedelta(minutes=n)


def rows(kind="before", offset="30", unit="m", count="4", every="", every_unit="m", to="auto"):
    return {"kind": [kind], "offset": [offset], "offset_unit": [unit], "count": [count], "every": [every], "every_unit": [every_unit], "to": [to]}


async def reset(db, tid, deadline):
    await db.execute(update(Task).where(Task.id == tid).values(deadline=deadline, reminder_step=0, next_reminder_at=None))
    await db.commit()


async def test_custom_rule_fires_each_step_once(client, seed, db):
    org = await seed.org()
    owner, w = await seed.user(org, role="owner"), await seed.user(org, "В", "Виконавець", tg_id=51, username="worker_51")
    ho = await seed.web_headers(owner)
    tid = await new_task(client, ho, assignee_ids=[str(w.id)], deadline=FUTURE)
    r = await client.post(f"/tasks/{tid}/reminders", data=rows(), headers=ho)  # за 30 хв, 4 рази: за 2 год, 1,5 год, 1 год, 30 хв
    assert "msg=reminders_saved" in r.headers["location"]
    base = utcnow()
    await reset(db, tid, base + M(130))  # кроки: +10, +40, +70, +100 хв

    assert await scheduler.run_reminders(SessionLocal, now=base) == 0
    assert await scheduler.run_reminders(SessionLocal, now=base + M(15)) == 1
    assert await scheduler.run_reminders(SessionLocal, now=base + M(15)) == 0  # повтору немає
    assert await scheduler.run_reminders(SessionLocal, now=base + M(75)) == 1  # крок +40 пропущено, надіслано +70
    assert await scheduler.run_reminders(SessionLocal, now=base + M(101)) == 1
    assert await scheduler.run_reminders(SessionLocal, now=base + M(500)) == 0  # правило «до дедлайну»: далі нічого
    assert await events_of(db, w.id) == ["task.assigned"] + ["task.deadline_reminder"] * 3
    bodies = (await db.execute(select(Notification.body).where(Notification.event == "task.deadline_reminder"))).scalars().all()
    assert any("близько 2 год" in b for b in bodies) and any("близько 30 хв" in b for b in bodies)
    page = (await client.get(f"/tasks/{tid}", headers=ho)).text
    assert "Нагадування" in page and "власні" in page and "✓" in page


async def test_org_default_task_override_permissions_and_validation(client, seed, db):
    org = await seed.org()
    owner, w = await seed.user(org, role="owner"), await seed.user(org, "В", "Виконавець")
    ho, hw = await seed.web_headers(owner), await seed.web_headers(w)
    tid = await new_task(client, ho, assignee_ids=[str(w.id)], deadline=FUTURE)
    assert "Нагадування про дедлайни" in (await client.get("/settings", headers=ho)).text
    assert (await client.post("/settings/reminders", data={"preset": "off"}, headers=hw)).status_code == 403
    assert "msg=reminders_saved" in (await client.post("/settings/reminders", data={"preset": "off"}, headers=ho)).headers["location"]

    base = utcnow()
    await reset(db, tid, base + M(60))
    assert await scheduler.run_reminders(SessionLocal, now=base + M(55)) == 0  # організація вимкнула нагадування
    assert await events_of(db, w.id) == ["task.assigned"]

    assert "err=forbidden" in (await client.post(f"/tasks/{tid}/reminders", data={"preset": "often"}, headers=hw)).headers["location"]
    bad = await client.post(f"/tasks/{tid}/reminders", data=rows(offset="abc"), headers=ho)
    assert "err=reminder_invalid" in bad.headers["location"]
    assert "err=reminder_invalid" in (await client.post(f"/tasks/{tid}/reminders", data={"preset": "nope"}, headers=ho)).headers["location"]

    await client.post(f"/tasks/{tid}/reminders", data=rows(offset="10", count="1"), headers=ho)  # власне правило сильніше за організацію
    await reset(db, tid, base + M(60))
    assert await scheduler.run_reminders(SessionLocal, now=base + M(55)) == 1
    assert "task.deadline_reminder" in await events_of(db, w.id)

    assert "msg=reminders_saved" in (await client.post(f"/tasks/{tid}/reminders", data={"preset": "default"}, headers=ho)).headers["location"]
    db.expire_all()
    assert (await db.execute(select(Task.reminder_rules).where(Task.id == tid))).scalar_one() is None  # знову як в організації
