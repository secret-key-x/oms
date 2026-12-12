from sqlalchemy import select

from app.models import Task
from tests.integration.test_notifications import events_of
from tests.integration.test_tasks import new_task


async def test_department_in_assignee_list_task_and_subtask(client, seed, db):
    org = await seed.org()
    d1, d2 = await seed.dept(org, "Медіа"), await seed.dept(org, "Організаційний")
    owner = await seed.user(org, role="owner")
    head1 = await seed.user(org, "Г", "Один", dept=d1, head=True)
    head2 = await seed.user(org, "Г", "Два", dept=d2, head=True)
    w1, w2 = await seed.user(org, "В", "Перший", dept=d1), await seed.user(org, "В", "Другий", dept=d2)
    ho, h1, h2 = await seed.web_headers(owner), await seed.web_headers(head1), await seed.web_headers(head2)

    tid = await new_task(client, ho, assignee_ids=[f"dept:{d1.id}"])  # відділ у списку виконавців
    db.expire_all()
    assert (await db.execute(select(Task.delegated_department_id).where(Task.id == tid))).scalar_one() == d1.id
    assert await events_of(db, head1.id) == ["task.department_assigned"] and await events_of(db, head2.id) == []
    assert (await client.get(f"/tasks/{tid}", headers=h1)).status_code == 200
    assert (await client.get(f"/tasks/{tid}", headers=h2)).status_code == 404
    assert "Чекає виконавця" in (await client.get(f"/tasks/{tid}", headers=h1)).text
    assert (await client.get("/tasks?scope=managed", headers=h1)).text.count("Зустріч з ветераном") == 1
    r = await client.post(f"/tasks/{tid}/assignees", data={"user_id": str(w1.id)}, headers=h1)  # голова відділу призначає людину
    assert "msg=assignee_added" in r.headers["location"]
    assert "Чекає виконавця" not in (await client.get(f"/tasks/{tid}", headers=h1)).text

    sub = await new_task(client, ho, parent_task_id=str(tid), title="Підзавдання", assignee_ids=[f"dept:{d2.id}"])  # те саме для підзавдання
    assert await events_of(db, head2.id) == ["task.department_assigned"]
    assert (await client.get(f"/tasks/{sub}", headers=h2)).status_code == 200
    assert (await client.get(f"/tasks/{tid}", headers=h2)).status_code == 200  # головне завдання бачить для контексту
    assert (await client.post(f"/tasks/{tid}/edit", data={"title": "х"}, headers=h2)).headers["location"].find("err=forbidden") > 0
    assert "msg=assignee_added" in (await client.post(f"/tasks/{sub}/assignees", data={"user_id": str(w2.id)}, headers=h2)).headers["location"]


async def test_department_option_rules(client, seed, db):
    org = await seed.org()
    d1, d2 = await seed.dept(org, "Медіа"), await seed.dept(org, "Без голови")
    owner = await seed.user(org, role="owner")
    head = await seed.user(org, "Г", "Голова", dept=d1, head=True)
    await seed.user(org, "Х", "Учасник", dept=d2)
    ho, hh = await seed.web_headers(owner), await seed.web_headers(head)
    tid = await new_task(client, ho)

    r = await client.post(f"/tasks/{tid}/assignees", data={"user_id": f"dept:{d2.id}"}, headers=ho)
    assert "err=department_no_head" in r.headers["location"]  # у відділу без голови обрати його не можна
    db.expire_all()
    assert (await db.execute(select(Task.delegated_department_id).where(Task.id == tid))).scalar_one() is None
    bad = await client.post("/tasks", data={"title": "Т", "delegate_department_id": str(d2.id)}, headers=ho)
    assert bad.status_code == 400 and "немає голови" in bad.text
    two = await client.post("/tasks", data={"title": "Т", "assignee_ids": [f"dept:{d1.id}", f"dept:{d2.id}"]}, headers=ho)
    assert two.status_code == 400

    assert "err=forbidden" in (await client.post(f"/tasks/{tid}/assignees", data={"user_id": f"dept:{d1.id}"}, headers=hh)).headers["location"]
    assert "msg=task_delegated" in (await client.post(f"/tasks/{tid}/assignees", data={"user_id": f"dept:{d1.id}"}, headers=ho)).headers["location"]
    assert (await client.get(f"/tasks/{tid}", headers=hh)).status_code == 200
    r = await client.post(f"/departments/{d1.id}/delete", headers=ho)
    assert "err=" in r.headers["location"]  # відділ із дорученими завданнями видалити не можна
    assert "msg=task_delegation_removed" in (await client.post(f"/tasks/{tid}/delegation/remove", headers=ho)).headers["location"]
    assert (await client.get(f"/tasks/{tid}", headers=hh)).status_code == 404
    assert (await client.post(f"/tasks/{tid}/delegation/remove", headers=hh)).status_code == 403
