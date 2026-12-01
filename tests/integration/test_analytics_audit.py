import csv
import datetime as dt
import io
import re
import uuid

from sqlalchemy import func, select

from app.models import AuditLog, Task, TaskAssignment
from app.models.base import utcnow
from tests.integration.test_tasks import new_task

DAY = dt.timedelta(days=1)


def add_task(db, org, author, dept, title, status, *, created_ago=10, completed_ago=None, deadline_in=None, priority="normal", parent=None):
    now = utcnow()
    t = Task(organization_id=org.id, title=title, status=status, priority=priority, author_id=author.id,
             department_id=dept.id if dept else None, created_at=now - created_ago * DAY,
             completed_at=now - completed_ago * DAY if completed_ago is not None else None,
             deadline=now + deadline_in * DAY if deadline_in is not None else None, parent_task_id=parent)
    db.add(t)
    return t


async def seed_scenario(seed, db):
    org = await seed.org()
    d1, d2 = await seed.dept(org, "Медіа"), await seed.dept(org, "Організаційний")
    owner = await seed.user(org, role="owner")
    head = await seed.user(org, "Г", "Голова", dept=d1, head=True)
    w = await seed.user(org, "В", "Виконавець", dept=d1)
    A = add_task(db, org, owner, d1, "A вчасно", "done", created_ago=10, completed_ago=5, deadline_in=-3)
    B = add_task(db, org, owner, d1, "B запізно", "done", created_ago=8, completed_ago=2, deadline_in=-4)
    C = add_task(db, org, owner, d1, "C вчасно", "done", created_ago=6, completed_ago=1, deadline_in=1)
    D = add_task(db, org, owner, d1, "D прострочене", "in_progress", created_ago=5, deadline_in=-1)
    E = add_task(db, org, owner, d1, "=HYPERLINK(\"http://evil\")", "needs_help", created_ago=4)
    F = add_task(db, org, owner, d2, "F інший відділ", "done", created_ago=7, completed_ago=3, deadline_in=2)
    await db.flush()
    add_task(db, org, owner, d1, "підзавдання", "done", created_ago=3, completed_ago=1, deadline_in=1, parent=A.id)
    for t, st in ((D, "accepted"), (E, "pending")):
        db.add(TaskAssignment(organization_id=org.id, task_id=t.id, user_id=w.id, status=st))
    db.add(TaskAssignment(organization_id=org.id, task_id=B.id, user_id=w.id, status="declined", responded_at=utcnow()))
    await db.commit()
    return org, d1, d2, owner, head, w


async def test_owner_sees_org_and_department_numbers(client, seed, db):
    org, d1, d2, owner, head, w = await seed_scenario(seed, db)
    ho = await seed.web_headers(owner)
    page = (await client.get("/analytics?days=30", headers=ho)).text
    assert "75%" in page and "Вчасно (4 із дедлайном)" in page  # 3 з 4: A, C, F вчасно, B запізно
    assert re.search(r'<div class="num">4</div><div>Виконано за період</div>', page)  # підзавдання не рахуються
    assert "Виконавець В" in page  # навантаження людей
    assert re.search(r'<div class="num">1</div><div>Відхилень виконавцями</div>', page)
    assert "Медіа" in page and "Організаційний" in page and 'class="bar-a"' in page
    only = (await client.get(f"/analytics?days=30&department={d1.id}", headers=ho)).text
    assert "67%" in only and "Аналітика: Медіа" in only and "Організаційний</a>" not in only


async def test_head_is_locked_to_own_department_and_members_are_denied(client, seed, db):
    org, d1, d2, owner, head, w = await seed_scenario(seed, db)
    hh = await seed.web_headers(head)
    page = (await client.get(f"/analytics?days=30&department={d2.id}", headers=hh)).text  # спроба підглянути чужий відділ
    assert "67%" in page and "Аналітика: Медіа" in page
    csv_text = (await client.get(f"/analytics/export.csv?days=30&department={d2.id}", headers=hh)).text
    assert "F інший відділ" not in csv_text and "A вчасно" in csv_text
    assert (await client.get("/analytics", headers=await seed.web_headers(w))).status_code == 403
    assert (await client.get("/analytics/export.csv", headers=await seed.web_headers(w))).status_code == 403


async def test_csv_export_is_safe_and_complete(client, seed, db):
    org, d1, d2, owner, head, w = await seed_scenario(seed, db)
    r = await client.get("/analytics/export.csv?days=30", headers=await seed.web_headers(owner))
    assert r.status_code == 200 and "text/csv" in r.headers["content-type"] and "attachment" in r.headers["content-disposition"]
    assert r.content.startswith(b"\xef\xbb\xbf")  # BOM для Excel
    rows = list(csv.reader(io.StringIO(r.text.lstrip("\ufeff"))))
    assert rows[0][0] == "Назва" and len(rows) == 8  # заголовок + 6 завдань + 1 підзавдання
    titles = {row[0]: row for row in rows[1:]}
    assert "'=HYPERLINK(\"http://evil\")" in titles  # захист від CSV-ін'єкції
    assert titles["підзавдання"][1] == "A вчасно" and titles["D прострочене"][9] == "так" and titles["A вчасно"][9] == "ні"
    assert titles["D прострочене"][5] == "Виконавець В" and titles["F інший відділ"][4] == "Організаційний"


async def test_analytics_is_tenant_isolated(client, seed, db):
    org, *_ = await seed_scenario(seed, db)
    other = await seed.org("other")
    foreign = await seed.user(other, role="owner")
    page = (await client.get("/analytics?days=30", headers=await seed.web_headers(foreign))).text
    assert "Виконавець В" not in page and "Медіа" not in page
    assert "A вчасно" not in (await client.get("/analytics/export.csv", headers=await seed.web_headers(foreign))).text


# ---------------- журнал подій ----------------
async def test_audit_viewer_filters_links_and_actors(client, seed, db):
    org = await seed.org()
    owner = await seed.user(org, role="owner")
    ho = await seed.web_headers(owner)
    r = await client.post("/departments", data={"name": "Медіа"}, headers=ho)
    dept_id = re.search(r"/departments/([0-9a-f-]{36})", r.headers["location"]).group(1)
    tid = await new_task(client, ho, title="Підготувати анонс")
    key = await seed.api_key(org)
    await client.post("/api/integration/v1/members", headers={"Authorization": f"Bearer {key}"}, json={"first_name": "А", "last_name": "Б", "telegram_id": 5})
    page = (await client.get("/audit", headers=ho)).text
    assert "Створено відділ" in page and f"/departments/{dept_id}" in page and f"/tasks/{tid}" in page
    assert "Тест Іван" in page and "API-ключ «test»" in page
    tasks_only = (await client.get("/audit?category=tasks", headers=ho)).text
    assert "Створено завдання" in tasks_only and "Створено відділ" not in tasks_only
    api_only = (await client.get("/audit?actor=api", headers=ho)).text
    assert "Додано учасника" in api_only and "Створено завдання" not in api_only
    tomorrow = (dt.date.today() + dt.timedelta(days=2)).isoformat()
    assert "Записів немає" in (await client.get(f"/audit?date_from={tomorrow}", headers=ho)).text
    assert "Створено відділ" in (await client.get("/audit?date_from=not-a-date&category=zzz&actor=zzz", headers=ho)).text  # некоректні фільтри ігноруються


async def test_audit_viewer_access_pagination_and_isolation(client, seed, db):
    org, other = await seed.org(), await seed.org("other")
    owner, member = await seed.user(org, role="owner"), await seed.user(org, "М", "Звичайний")
    foreign = await seed.user(other, role="owner")
    for i in range(120):
        db.add(AuditLog(organization_id=org.id, actor_user_id=owner.id, action="department.created", entity_type="department", diff={"name": f"D{i}"}))
    db.add(AuditLog(organization_id=other.id, actor_user_id=foreign.id, action="department.created", entity_type="department", diff={"name": "ЧУЖИЙ"}))
    await db.commit()
    ho = await seed.web_headers(owner)
    p1 = (await client.get("/audit", headers=ho)).text
    assert "Записів: 120" in p1 and "1 / 3" in p1 and "ЧУЖИЙ" not in p1
    assert "3 / 3" in (await client.get("/audit?page=3", headers=ho)).text
    assert (await client.get("/audit", headers=await seed.web_headers(member))).status_code == 403
    assert "ЧУЖИЙ" in (await client.get("/audit", headers=await seed.web_headers(foreign))).text
