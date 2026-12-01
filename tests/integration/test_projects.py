import html as htmllib
import json
import re
import uuid

from sqlalchemy import func, select, update

from app.models import AuditLog, Project, Task, TaskComment
from tests.integration.conftest import bearer
from tests.integration.test_notifications import events_of
from tests.integration.test_tasks import act, new_task, status_of

FUTURE = "2999-06-01"


async def make_project(client, headers, name="Зустріч з ветераном", **data) -> uuid.UUID:
    r = await client.post("/projects", data={"name": name, **data}, headers=headers)
    assert r.status_code == 303 and "msg=project_created" in r.headers["location"], r.text
    return uuid.UUID(re.search(r"/projects/([0-9a-f-]{36})", r.headers["location"]).group(1))


async def add_card(client, headers, pid, title="Анонс", **data) -> str:
    r = await client.post(f"/projects/{pid}/tasks", data={"title": title, **data}, headers=headers)
    assert "msg=task_added" in r.headers["location"], r.headers["location"]


async def task_id(db, title) -> uuid.UUID:
    return (await db.execute(select(Task.id).where(Task.title == title))).scalar_one()


async def move(client, headers, pid, tid, to, note=""):
    r = await client.post(f"/projects/{pid}/move", data={"task_id": str(tid), "to": to, "note": note}, headers=headers)
    assert r.status_code == 303, r.text
    return r.headers["location"]


async def test_event_template_creates_tasks_with_lead_as_curator(client, seed, db):
    org = await seed.org()
    owner = await seed.user(org, role="owner")
    pid = await make_project(client, await seed.web_headers(owner), deadline=FUTURE, template="event", color="teal")
    rows = (await db.execute(select(Task.title, Task.project_id, Task.curator_id, Task.status, Task.deadline, Task.department_id).order_by(Task.title))).all()
    assert len(rows) == 6 and all(r.project_id == pid and r.curator_id == owner.id and r.status == "created" for r in rows)
    assert {r.title for r in rows} >= {"Забронювати приміщення", "Підготувати анонс", "Провести захід"}
    assert all(r.deadline is not None and r.deadline.year == 2999 for r in rows)
    project = (await db.execute(select(Project))).scalar_one()
    assert (project.lead_id, project.color, project.status) == (owner.id, "teal", "active")
    assert "project.created" in (await db.execute(select(AuditLog.action))).scalars().all()


async def test_empty_template_and_validation(client, seed, db):
    org = await seed.org()
    ho = await seed.web_headers(await seed.user(org, role="owner"))
    await make_project(client, ho)
    assert (await db.execute(select(func.count()).select_from(Task))).scalar_one() == 0
    for data, err in (({"name": ""}, "invalid_input"), ({"name": "х", "color": "magenta"}, "invalid_input"),
                      ({"name": "х", "template": "nope"}, "invalid_input"), ({"name": "х", "deadline": "2000-01-01"}, "deadline_in_past"),
                      ({"name": "х", "deadline": "not-a-date"}, "invalid_input")):
        r = await client.post("/projects", data=data, headers=ho)
        assert f"err={err}" in r.headers["location"], (data, r.headers["location"])


async def test_head_is_limited_to_own_department_and_member_cannot_create(client, seed, db):
    org = await seed.org()
    d1, d2 = await seed.dept(org, "Медіа"), await seed.dept(org, "Організаційний")
    head = await seed.user(org, "Г", "Голова", dept=d1, head=True)
    mine, other = await seed.user(org, "С", "Свій", dept=d1), await seed.user(org, "Ч", "Чужий", dept=d2)
    hh = await seed.web_headers(head)
    await make_project(client, hh, name="Проєкт відділу", department_id=str(d2.id))  # чужий відділ ігнорується
    assert (await db.execute(select(Project.department_id))).scalar_one() == d1.id
    bad = await client.post("/projects", data={"name": "Х", "lead_id": str(other.id)}, headers=hh)
    assert "err=lead_not_allowed" in bad.headers["location"]
    await make_project(client, hh, name="З керівником", lead_id=str(mine.id))
    assert await events_of(db, mine.id) == ["project.lead_assigned"]
    assert (await client.post("/projects", data={"name": "Х"}, headers=await seed.web_headers(mine))).status_code == 403


async def test_visibility_participants_see_only_their_cards(client, seed, db):
    org = await seed.org()
    d1, d2 = await seed.dept(org, "Медіа"), await seed.dept(org, "Організаційний")
    owner = await seed.user(org, role="owner")
    head1, head2 = await seed.user(org, "Г", "Один", dept=d1, head=True), await seed.user(org, "Г", "Два", dept=d2, head=True)
    w, other_w, outsider = (await seed.user(org, "В", "Виконавець", dept=d1), await seed.user(org, "І", "Інший", dept=d1),
                            await seed.user(org, "С", "Стороння"))
    ho = await seed.web_headers(owner)
    pid = await make_project(client, ho, name="Секретний проєкт", department_id=str(d1.id))
    await add_card(client, ho, pid, "Картка Виконавця", assignee_id=str(w.id))
    await add_card(client, ho, pid, "Картка Іншого", assignee_id=str(other_w.id))

    def board(user):
        return seed.web_headers(user)

    full = (await client.get(f"/projects/{pid}", headers=await board(head1))).text
    assert "Картка Виконавця" in full and "Картка Іншого" in full and "Налаштування проєкту" in full
    mine = (await client.get(f"/projects/{pid}", headers=await board(w))).text
    assert "Картка Виконавця" in mine and "Картка Іншого" not in mine and "Налаштування проєкту" not in mine
    assert "Секретний проєкт" in (await client.get("/projects", headers=await board(w))).text
    for u in (outsider, head2):
        assert (await client.get(f"/projects/{pid}", headers=await board(u))).status_code == 404
        assert "Секретний проєкт" not in (await client.get("/projects", headers=await board(u))).text
    assert (await client.post(f"/projects/{pid}/status", data={"action": "archive"}, headers=await board(w))).status_code == 403
    assert (await client.post(f"/projects/{pid}/edit", data={"name": "Зламано"}, headers=await board(w))).status_code == 403


async def test_cards_move_through_the_task_state_machine(client, seed, db):
    org = await seed.org()
    owner, w = await seed.user(org, role="owner"), await seed.user(org, "В", "Виконавець")
    ho, hw = await seed.web_headers(owner), await seed.web_headers(w)
    pid = await make_project(client, ho)
    await add_card(client, ho, pid, "Підготувати анонс", assignee_id=str(w.id))
    tid = await task_id(db, "Підготувати анонс")
    page = (await client.get(f"/projects/{pid}", headers=ho)).text
    assert page.index('data-status="pending_acceptance"') < page.index("Підготувати анонс") < page.index('data-status="in_progress"')

    assert "err=move_not_allowed" in await move(client, ho, pid, tid, "in_progress")  # керівник не може прийняти за виконавця
    assert "err=move_not_allowed" in await move(client, hw, pid, tid, "done")  # стрибок через перевірку неможливий
    assert "msg=task_moved" in await move(client, hw, pid, tid, "in_progress")
    assert await status_of(db, tid) == "in_progress"
    raw = re.search(r"data-moves='([^']*)'", (await client.get(f"/projects/{pid}", headers=hw)).text).group(1)
    assert set(json.loads(htmllib.unescape(raw))) == {"needs_help", "in_review"}  # картка знає, куди її можна перемістити

    assert "err=reason_required" in await move(client, hw, pid, tid, "needs_help")  # потрібне пояснення
    assert "msg=task_moved" in await move(client, hw, pid, tid, "needs_help", "Потрібен ключ від зали")
    db.expire_all()
    assert (await db.execute(select(TaskComment.kind, TaskComment.body))).one() == ("problem", "Потрібен ключ від зали")
    assert "msg=task_moved" in await move(client, hw, pid, tid, "in_progress")
    assert "msg=task_moved" in await move(client, hw, pid, tid, "in_review")
    assert "err=move_not_allowed" in await move(client, hw, pid, tid, "done")  # виконавець не підтверджує себе
    assert "err=reason_required" in await move(client, ho, pid, tid, "in_progress")  # повернення потребує пояснення
    assert "msg=task_moved" in await move(client, ho, pid, tid, "done")
    assert await status_of(db, tid) == "done"
    assert (await db.execute(select(Task.completed_at))).scalar_one() is not None
    assert "msg=task_moved" in await move(client, ho, pid, tid, "in_progress")  # «відкрити знову»
    kinds = (await db.execute(select(AuditLog.action).where(AuditLog.entity_id == tid))).scalars().all()
    assert {"task.accept", "task.need_help", "task.submit", "task.approve", "task.reopen"} <= set(kinds)  # журнал той самий, що й на сторінці завдання


async def test_move_rejects_foreign_cards_and_subtasks(client, seed, db):
    org = await seed.org()
    owner = await seed.user(org, role="owner")
    ho = await seed.web_headers(owner)
    p1, p2 = await make_project(client, ho, name="Перший"), await make_project(client, ho, name="Другий")
    await add_card(client, ho, p1, "Картка першого")
    tid = await task_id(db, "Картка першого")
    r = await client.post(f"/projects/{p2}/move", data={"task_id": str(tid), "to": "in_progress"}, headers=ho)
    assert r.status_code == 404  # картка з іншого проєкту
    sub = await new_task(client, ho, parent_task_id=str(tid), title="Підзавдання")
    assert (await db.execute(select(Task.project_id).where(Task.id == sub))).scalar_one() == p1  # успадковує проєкт
    assert (await client.post(f"/projects/{p1}/move", data={"task_id": str(sub), "to": "in_progress"}, headers=ho)).status_code == 404  # на дошці лише головні завдання


async def test_quick_add_defaults_and_permissions(client, seed, db):
    org = await seed.org()
    d1 = await seed.dept(org, "Медіа")
    owner = await seed.user(org, role="owner")
    head = await seed.user(org, "Г", "Голова", dept=d1, head=True)
    lead_member = await seed.user(org, "Л", "Лідер", dept=d1)
    ho, hh, hl = await seed.web_headers(owner), await seed.web_headers(head), await seed.web_headers(lead_member)
    pid = await make_project(client, ho, name="Керує лідер", lead_id=str(lead_member.id), department_id=str(d1.id))
    await add_card(client, ho, pid, "Від Голови", priority="high", deadline="2999-01-01T10:00")
    row = (await db.execute(select(Task.curator_id, Task.priority, Task.project_id, Task.department_id).where(Task.title == "Від Голови"))).one()
    assert row == (lead_member.id, "high", pid, d1.id)  # керівник проєкту стає куратором
    await add_card(client, hh, pid, "Від голови відділу")  # голова відділу проєкту теж може
    r = await client.post(f"/projects/{pid}/tasks", data={"title": "Від учасника"}, headers=hl)
    assert r.status_code == 403  # керівник-учасник не створює завдань: це права голів
    page = (await client.get(f"/projects/{pid}", headers=hl)).text
    assert "Налаштування проєкту" in page and "+ Додати завдання" not in page  # проєкт керує, але додати картку не може
    assert "Від Голови" in page  # куратор бачить свої картки


async def test_project_lifecycle_and_deletion_rules(client, seed, db):
    org = await seed.org()
    owner = await seed.user(org, role="owner")
    ho = await seed.web_headers(owner)
    pid = await make_project(client, ho)
    await add_card(client, ho, pid, "Єдине завдання")
    tid = await task_id(db, "Єдине завдання")

    async def status(action):
        return (await client.post(f"/projects/{pid}/status", data={"action": action}, headers=ho)).headers["location"]

    assert "err=project_open_tasks" in await status("complete")  # автоматичного завершення немає
    assert "err=action_not_allowed" in await status("reopen")
    await act(client, ho, tid, "cancel", "Не потрібне")
    assert "msg=project_completed" in await status("complete")
    db.expire_all()
    assert (await db.execute(select(Project.status, Project.completed_at))).one()[0] == "completed"
    assert "err=project_not_active" in (await client.post(f"/projects/{pid}/tasks", data={"title": "Пізно"}, headers=ho)).headers["location"]
    assert "Завершений" in (await client.get(f"/projects/{pid}", headers=ho)).text
    assert "Зустріч з ветераном" not in (await client.get("/projects", headers=ho)).text  # список активних не показує завершені
    assert "msg=project_reopened" in await status("reopen")
    assert "msg=project_archived" in await status("archive")
    assert "msg=project_unarchived" in await status("unarchive")
    assert "err=project_has_tasks" in (await client.post(f"/projects/{pid}/delete", headers=ho)).headers["location"]
    empty = await make_project(client, ho, name="Порожній")
    assert "msg=project_deleted" in (await client.post(f"/projects/{empty}/delete", headers=ho)).headers["location"]
    assert (await client.get(f"/projects/{empty}", headers=ho)).status_code == 404
    assert (await client.post(f"/projects/{pid}/status", data={"action": "explode"}, headers=ho)).headers["location"].find("err=invalid_input") > 0


async def test_edit_project_lead_notification_and_department_rules(client, seed, db):
    org = await seed.org()
    d1, d2 = await seed.dept(org, "Медіа"), await seed.dept(org, "Організаційний")
    owner = await seed.user(org, role="owner")
    head = await seed.user(org, "Г", "Голова", dept=d1, head=True)
    new_lead = await seed.user(org, "Н", "Новий", dept=d1)
    ho, hh = await seed.web_headers(owner), await seed.web_headers(head)
    pid = await make_project(client, ho, name="Старе ім'я", department_id=str(d1.id))
    r = await client.post(f"/projects/{pid}/edit", data={"name": "Нове ім'я", "color": "red", "deadline": FUTURE, "lead_id": str(new_lead.id), "description": "Опис"}, headers=ho)
    assert "msg=project_updated" in r.headers["location"]
    p = (await db.execute(select(Project.name, Project.color, Project.lead_id, Project.description))).one()
    assert p == ("Нове ім'я", "red", new_lead.id, "Опис") and await events_of(db, new_lead.id) == ["project.lead_assigned"]
    assert "err=deadline_in_past" in (await client.post(f"/projects/{pid}/edit", data={"name": "х", "deadline": "2000-01-01"}, headers=ho)).headers["location"]
    assert "err=invalid_input" in (await client.post(f"/projects/{pid}/edit", data={"name": "х", "color": "zzz"}, headers=ho)).headers["location"]
    # голова відділу керує проєктом свого відділу, але не може віддати його в чужий відділ
    ok = await client.post(f"/projects/{pid}/edit", data={"name": "Від голови", "lead_id": ""}, headers=hh)
    assert "msg=project_updated" in ok.headers["location"]
    bad = await client.post(f"/projects/{pid}/edit", data={"name": "х", "department_id": str(d2.id)}, headers=hh)
    assert bad.status_code == 403
    assert "msg=project_updated" in (await client.post(f"/projects/{pid}/edit", data={"name": "х", "department_id": str(d2.id)}, headers=ho)).headers["location"]
    assert (await client.get(f"/projects/{pid}", headers=hh)).status_code == 404  # після переносу голова відділу 1 його вже не бачить


async def test_moving_existing_task_between_projects(client, seed, db):
    org = await seed.org()
    d1 = await seed.dept(org, "Медіа")
    owner = await seed.user(org, role="owner")
    head = await seed.user(org, "Г", "Голова", dept=d1, head=True)
    ho, hh = await seed.web_headers(owner), await seed.web_headers(head)
    mine, foreign = await make_project(client, ho, name="Свій", department_id=str(d1.id)), await make_project(client, ho, name="Чужий")
    tid = await new_task(client, hh, title="Мандрівне завдання")
    sub = await new_task(client, hh, parent_task_id=str(tid), title="Підзавдання")
    async def set_project(headers, value):
        return (await client.post(f"/tasks/{tid}/project", data={"project_id": str(value) if value else ""}, headers=headers)).headers["location"]
    assert "err=forbidden" in await set_project(hh, foreign)  # голова не керує проєктом без відділу
    assert "msg=task_project_changed" in await set_project(hh, mine)
    for t in (tid, sub):
        assert (await db.execute(select(Task.project_id).where(Task.id == t))).scalar_one() == mine
    assert "Свій" in (await client.get(f"/tasks/{tid}", headers=hh)).text
    assert "msg=task_project_changed" in await set_project(ho, foreign)
    assert (await db.execute(select(Task.project_id).where(Task.id == sub))).scalar_one() == foreign  # підзавдання слідують за головним
    assert "msg=task_project_changed" in await set_project(ho, None)
    assert (await db.execute(select(Task.project_id).where(Task.id == tid))).scalar_one() is None
    assert (await client.post(f"/tasks/{sub}/project", data={"project_id": str(mine)}, headers=ho)).headers["location"].find("err=invalid_input") > 0
    await client.post(f"/projects/{foreign}/status", data={"action": "archive"}, headers=ho)
    assert "err=project_not_active" in await set_project(ho, foreign)


async def test_task_created_with_project_via_form(client, seed, db):
    org = await seed.org()
    owner = await seed.user(org, role="owner")
    ho = await seed.web_headers(owner)
    pid = await make_project(client, ho)
    tid = await new_task(client, ho, title="З проєктом", project_id=str(pid))
    assert (await db.execute(select(Task.project_id, Task.curator_id).where(Task.id == tid))).one() == (pid, owner.id)
    assert "Зустріч з ветераном" in (await client.get(f"/tasks/{tid}", headers=ho)).text


async def test_deactivating_lead_clears_project_lead_and_department_with_projects_is_kept(client, seed, db):
    org = await seed.org()
    d1 = await seed.dept(org, "Медіа")
    owner = await seed.user(org, role="owner")
    lead = await seed.user(org, "Л", "Лідер", dept=d1)
    key = await seed.api_key(org)
    pid = await make_project(client, await seed.web_headers(owner), lead_id=str(lead.id), department_id=str(d1.id))
    await client.delete(f"/api/integration/v1/members/{lead.id}", headers=bearer(key))
    db.expire_all()
    assert (await db.execute(select(Project.lead_id))).scalar_one() is None
    assert "project.lead_changed" in (await db.execute(select(AuditLog.action))).scalars().all()
    r = await client.post(f"/departments/{d1.id}/delete", headers=await seed.web_headers(owner))
    assert "err=department_has_projects" in r.headers["location"]


async def test_dashboard_analytics_and_tenant_isolation(client, seed, db):
    a, b = await seed.org("a"), await seed.org("b")
    owner_a, owner_b = await seed.user(a, role="owner"), await seed.user(b, role="owner")
    ha, hb = await seed.web_headers(owner_a), await seed.web_headers(owner_b)
    pid = await make_project(client, ha, name="Проєкт організації А", deadline=FUTURE)
    assert "Проєкт організації А" in (await client.get("/", headers=ha)).text
    assert "Проєкт організації А" in (await client.get("/analytics?days=30", headers=ha)).text
    assert "Проєкт організації А" not in (await client.get("/", headers=hb)).text
    assert "Проєкт організації А" not in (await client.get("/projects?status=all", headers=hb)).text
    for method, url in (("get", f"/projects/{pid}"), ("post", f"/projects/{pid}/edit"), ("post", f"/projects/{pid}/delete"),
                        ("post", f"/projects/{pid}/status"), ("post", f"/projects/{pid}/tasks")):
        r = await getattr(client, method)(url, headers=hb, **({"data": {"name": "х", "action": "archive", "title": "т"}} if method == "post" else {}))
        assert r.status_code == 404, (method, url)
    page = (await client.get("/projects", headers=ha)).text
    assert 'href="/projects"' in page


async def test_list_tabs_by_status(client, seed, db):
    org = await seed.org()
    ho = await seed.web_headers(await seed.user(org, role="owner"))
    active, done = await make_project(client, ho, name="Активний один"), await make_project(client, ho, name="Завершений один")
    await client.post(f"/projects/{done}/status", data={"action": "complete"}, headers=ho)
    assert "Активний один" in (await client.get("/projects", headers=ho)).text
    assert "Завершений один" not in (await client.get("/projects", headers=ho)).text
    assert "Завершений один" in (await client.get("/projects?status=completed", headers=ho)).text
    both = (await client.get("/projects?status=all", headers=ho)).text
    assert "Активний один" in both and "Завершений один" in both
    assert "Активний один" in (await client.get("/projects?status=garbage", headers=ho)).text  # невідомий стан = активні
