import datetime as dt

from sqlalchemy import select, update

from app.core.db import SessionLocal
from app.models import Organization, Task
from app.models.base import utcnow
from app.modules.notifications import scheduler
from tests.integration.test_notifications import events_of
from tests.integration.test_tasks import new_task

FUTURE = "2999-01-01T10:00"
M = lambda n: dt.timedelta(minutes=n)


def fields(kind="before", offset="30", unit="m", count="4", every="", every_unit="m", to="auto", **extra):
    return {"kind": kind, "offset": offset, "offset_unit": unit, "count": count, "every": every, "every_unit": every_unit, "to": to, **extra}


async def reset(db, tid, deadline):
    await db.execute(update(Task).where(Task.id == tid).values(deadline=deadline, reminder_step=0, next_reminder_at=None))
    await db.commit()


async def rules_of(db, tid):
    db.expire_all()
    return (await db.execute(select(Task.reminder_rules).where(Task.id == tid))).scalar_one()


async def test_template_plus_custom_plates_fire_on_schedule(client, seed, db):
    org = await seed.org()
    owner, w = await seed.user(org, role="owner"), await seed.user(org, "В", "Виконавець", tg_id=51, username="worker_51")
    ho, hw = await seed.web_headers(owner), await seed.web_headers(w)
    r = await client.post("/settings/reminders/templates", data=fields(name="Інтенсивний", description="кожні пів години"), headers=ho)
    assert "msg=reminders_saved" in r.headers["location"]
    assert (await client.post("/settings/reminders/templates", data=fields(name="Х"), headers=hw)).status_code == 403
    settings = (await db.execute(select(Organization.settings))).scalar_one()
    tpl_id = settings["reminders"]["templates"][0]["id"]
    page = (await client.get("/settings", headers=ho)).text
    assert "Інтенсивний" in page and "кожні пів години" in page and "за 2 год, 1 год 30 хв, 1 год, 30 хв до дедлайну" in page

    tid = await new_task(client, ho, assignee_ids=[str(w.id)], deadline=FUTURE)
    assert "msg=reminders_saved" in (await client.post(f"/tasks/{tid}/reminders/add", data={"template": tpl_id}, headers=ho)).headers["location"]
    custom = await client.post(f"/tasks/{tid}/reminders/add", data=fields(kind="after", offset="5", count="1", to="confirmer"), headers=ho)
    assert "msg=reminders_saved" in custom.headers["location"]
    plates = await rules_of(db, tid)
    assert [p["title"] for p in plates] == ["Стандартні", "Інтенсивний", "Власне нагадування"]  # за замовчуванням одна, решту додано
    text = (await client.get(f"/tasks/{tid}", headers=ho)).text
    assert "Інтенсивний" in text and "Власне нагадування" in text and "Стандартні" in text and "Розклад" in text

    base = utcnow()
    await reset(db, tid, base + M(2000))  # r24 +560, r2/m:120 +1880, m:90 +1910, m:60 +1940, m:30 +1970, overdue +2000, o:5 +2005
    assert await scheduler.run_reminders(SessionLocal, now=base + M(100)) == 0
    assert await scheduler.run_reminders(SessionLocal, now=base + M(600)) == 1  # r24
    assert await scheduler.run_reminders(SessionLocal, now=base + M(1950)) == 1  # +1880..+1940 пропущено, надіслано m:60
    assert await scheduler.run_reminders(SessionLocal, now=base + M(1950)) == 0
    assert await scheduler.run_reminders(SessionLocal, now=base + M(2010)) == 1  # m:30 і overdue настали: найпізніший overdue
    assert await events_of(db, w.id) == ["task.assigned", "task.deadline_reminder", "task.deadline_reminder", "task.overdue"]
    assert await scheduler.run_reminders(SessionLocal, now=base + M(2100)) == 1  # o:5, лише куратору
    assert await events_of(db, owner.id) == ["task.overdue", "task.overdue"]
    assert (await events_of(db, w.id)).count("task.overdue") == 1

    assert "msg=reminders_saved" in (await client.post(f"/tasks/{tid}/reminders/1/delete", headers=ho)).headers["location"]
    assert [p["title"] for p in await rules_of(db, tid)] == ["Стандартні", "Власне нагадування"]
    assert "err=reminder_invalid" in (await client.post(f"/tasks/{tid}/reminders/9/delete", headers=ho)).headers["location"]
    assert "msg=reminders_saved" in (await client.post(f"/tasks/{tid}/reminders/reset", headers=ho)).headers["location"]
    assert await rules_of(db, tid) is None  # знову як в організації


async def test_subtask_plates_permissions_validation_and_org_default(client, seed, db):
    org = await seed.org()
    owner, w = await seed.user(org, role="owner"), await seed.user(org, "В", "Виконавець")
    ho, hw = await seed.web_headers(owner), await seed.web_headers(w)
    parent = await new_task(client, ho, deadline=FUTURE)
    sub = await new_task(client, ho, parent_task_id=str(parent), title="Підзавдання", assignee_ids=[str(w.id)], deadline=FUTURE)
    assert "msg=reminders_saved" in (await client.post(f"/tasks/{sub}/reminders/add", data=fields(), headers=ho)).headers["location"]
    assert len(await rules_of(db, sub)) == 2 and await rules_of(db, parent) is None  # підзавдання має власні плашки
    assert "Нагадування" in (await client.get(f"/tasks/{sub}", headers=ho)).text

    assert "err=forbidden" in (await client.post(f"/tasks/{sub}/reminders/add", data=fields(), headers=hw)).headers["location"]
    assert "err=reminder_invalid" in (await client.post(f"/tasks/{sub}/reminders/add", data=fields(offset="abc"), headers=ho)).headers["location"]
    assert "err=reminder_invalid" in (await client.post(f"/tasks/{sub}/reminders/add", data={"template": "zzz"}, headers=ho)).headers["location"]
    assert "err=reminder_invalid" in (await client.post(f"/tasks/{sub}/reminders/add", data=fields(offset=""), headers=ho)).headers["location"]
    assert (await client.post("/settings/reminders/default", data={"template": "off"}, headers=hw)).status_code == 403

    other = await new_task(client, ho, title="Інше", assignee_ids=[str(w.id)], deadline=FUTURE)
    assert "msg=reminders_saved" in (await client.post("/settings/reminders/default", data={"template": "off"}, headers=ho)).headers["location"]
    base = utcnow()
    await reset(db, other, base + M(60))
    assert await scheduler.run_reminders(SessionLocal, now=base + M(55)) == 0  # організація вимкнула нагадування
    assert "task.deadline_reminder" not in await events_of(db, w.id)
    assert "msg=reminders_saved" in (await client.post("/settings/reminders/default", data={"template": ""}, headers=ho)).headers["location"]
    assert "err=reminder_invalid" in (await client.post("/settings/reminders/default", data={"template": "nope"}, headers=ho)).headers["location"]
