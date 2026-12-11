from sqlalchemy import select

from app.models import Task
from tests.integration.test_notifications import events_of
from tests.integration.test_tasks import new_task


async def test_delegate_on_create_notifies_head_who_assigns(client, seed, db):
    org = await seed.org()
    d1 = await seed.dept(org, "Медіа")
    owner = await seed.user(org, role="owner")
    head = await seed.user(org, "Г", "Голова", dept=d1, head=True)
    w = await seed.user(org, "В", "Виконавець", dept=d1)
    ho, hh = await seed.web_headers(owner), await seed.web_headers(head)
    tid = await new_task(client, ho, delegate_department_id=str(d1.id))
    db.expire_all()
    assert (await db.execute(select(Task.department_id).where(Task.id == tid))).scalar_one() == d1.id
    assert await events_of(db, head.id) == ["task.department_assigned"]
    assert (await client.get(f"/tasks/{tid}", headers=hh)).status_code == 200
    r = await client.post(f"/tasks/{tid}/assignees", data={"user_id": str(w.id)}, headers=hh)
    assert "msg=assignee_added" in r.headers["location"]


async def test_delegate_existing_task_rules(client, seed, db):
    org = await seed.org()
    d1, d2 = await seed.dept(org, "Медіа"), await seed.dept(org, "Без голови")
    owner = await seed.user(org, role="owner")
    head = await seed.user(org, "Г", "Голова", dept=d1, head=True)
    await seed.user(org, "Х", "Учасник", dept=d2)
    ho, hh = await seed.web_headers(owner), await seed.web_headers(head)
    tid = await new_task(client, ho)
    sub = await new_task(client, ho, parent_task_id=str(tid), title="Підзавдання")

    r = await client.post(f"/tasks/{tid}/delegate", data={"department_id": str(d1.id)}, headers=ho)
    assert "msg=task_delegated" in r.headers["location"]
    db.expire_all()
    assert (await db.execute(select(Task.department_id).where(Task.id == sub))).scalar_one() == d1.id  # підзавдання слідує
    assert await events_of(db, head.id) == ["task.department_assigned"]

    r = await client.post(f"/tasks/{tid}/delegate", data={"department_id": str(d2.id)}, headers=ho)
    assert "err=department_no_head" in r.headers["location"]  # у відділу без голови передати не можна
    db.expire_all()
    assert (await db.execute(select(Task.department_id).where(Task.id == tid))).scalar_one() == d1.id  # відкат

    assert (await client.post(f"/tasks/{tid}/delegate", data={"department_id": str(d1.id)}, headers=hh)).status_code == 403
    assert "err=invalid_input" in (await client.post(f"/tasks/{sub}/delegate", data={"department_id": str(d1.id)}, headers=ho)).headers["location"]
