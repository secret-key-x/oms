import datetime as dt
import re
import uuid

from sqlalchemy import select, update

from app.models import Task, TaskAssignment, TaskComment
from tests.integration.conftest import bearer

FUTURE = "2999-01-01T10:00"


async def new_task(client, headers, **kw) -> uuid.UUID:
    data = {"title": "Зустріч з ветераном", "priority": "normal", **kw}
    r = await client.post("/tasks", data=data, headers=headers)
    assert r.status_code == 303, r.text
    return uuid.UUID(re.search(r"/tasks/([0-9a-f-]{36})", r.headers["location"]).group(1))


async def status_of(db, task_id) -> str:
    db.expire_all()
    return (await db.execute(select(Task.status).where(Task.id == task_id))).scalar_one()


async def act(client, headers, task_id, action, note="") -> str:
    r = await client.post(f"/tasks/{task_id}/action", data={"action": action, "note": note}, headers=headers)
    assert r.status_code == 303, r.text
    return r.headers["location"]


async def test_curator_flow_with_subtasks_requires_explicit_confirmation(client, seed, db):
    org = await seed.org()
    owner = await seed.user(org, "Го", "Лова", role="owner")
    a, b = await seed.user(org, "А", "Перший"), await seed.user(org, "Б", "Другий")
    ho, ha, hb = [await seed.web_headers(u) for u in (owner, a, b)]

    parent = await new_task(client, ho, curator_id=str(owner.id), deadline=FUTURE)
    s1 = await new_task(client, ho, parent_task_id=str(parent), title="Зв'язатися", assignee_ids=[str(a.id)], deadline=FUTURE)
    s2 = await new_task(client, ho, parent_task_id=str(parent), title="Узгодити дату", assignee_ids=[str(b.id)], deadline=FUTURE)
    assert await status_of(db, s1) == "pending_acceptance"
    assert (await client.get(f"/tasks/{parent}", headers=ha)).status_code == 200  # виконавець бачить контекст

    assert "err=action_not_allowed" in await act(client, ha, s1, "submit")  # спершу треба прийняти
    assert "msg=action_start" in await act(client, ho, parent, "start")
    for h, s in ((ha, s1), (hb, s2)):
        await act(client, h, s, "accept")
        if s == s2:
            assert "err=subtasks_not_done" in await act(client, ho, parent, "approve")
        await act(client, h, s, "submit")
        assert await status_of(db, s) == "done"  # підзавдання не проходять перевірку

    assert await status_of(db, parent) == "in_progress"  # автозавершення немає
    assert "err=action_not_allowed" in await act(client, ha, parent, "approve")  # не куратор
    assert "msg=action_approve" in await act(client, ho, parent, "approve")
    assert await status_of(db, parent) == "done"


async def test_head_limited_to_own_department(client, seed, db):
    org = await seed.org()
    d1, d2 = await seed.dept(org, "Медіа"), await seed.dept(org, "Організаційний")
    head = await seed.user(org, "Г", "Л", dept=d1, head=True)
    mine, other = await seed.user(org, "С", "Свій", dept=d1), await seed.user(org, "Ч", "Чужий", dept=d2)
    h = await seed.web_headers(head)
    r = await client.post("/tasks", data={"title": "Т", "assignee_ids": [str(other.id)]}, headers=h)
    assert r.status_code == 400 and "Голова відділу призначає" in r.text
    r = await client.post("/tasks", data={"title": "Т", "curator_id": str(other.id)}, headers=h)
    assert r.status_code == 400 and "не можна призначити куратором" in r.text
    tid = await new_task(client, h, assignee_ids=[str(mine.id)], department_id=str(d2.id))  # чужий відділ ігнорується
    db.expire_all()
    assert (await db.execute(select(Task.department_id).where(Task.id == tid))).scalar_one() == d1.id


async def test_plain_member_cannot_create_tasks(client, seed):
    org = await seed.org()
    m = await seed.user(org, "М", "Звичайний")
    h = await seed.web_headers(m)
    assert (await client.post("/tasks", data={"title": "Т"}, headers=h)).status_code == 403
    assert (await client.get("/tasks/new", headers=h)).status_code == 403


async def test_task_visibility(client, seed):
    org = await seed.org()
    d1, d2 = await seed.dept(org, "А"), await seed.dept(org, "Б")
    owner = await seed.user(org, role="owner")
    head1, head2 = await seed.user(org, "Г", "Один", dept=d1, head=True), await seed.user(org, "Г", "Два", dept=d2, head=True)
    worker, outsider = await seed.user(org, "В", "Виконавець", dept=d1), await seed.user(org, "С", "Стороння")
    tid = await new_task(client, await seed.web_headers(head1), assignee_ids=[str(worker.id)])
    codes = {}
    for name, u in (("owner", owner), ("head1", head1), ("worker", worker), ("head2", head2), ("outsider", outsider)):
        codes[name] = (await client.get(f"/tasks/{tid}", headers=await seed.web_headers(u))).status_code
    assert codes == {"owner": 200, "head1": 200, "worker": 200, "head2": 404, "outsider": 404}


async def test_decline_needs_reason_and_task_returns_to_created(client, seed, db):
    org = await seed.org()
    owner, w = await seed.user(org, role="owner"), await seed.user(org, "В", "Виконавець")
    ho, hw = await seed.web_headers(owner), await seed.web_headers(w)
    tid = await new_task(client, ho, assignee_ids=[str(w.id)])
    assert "err=reason_required" in await act(client, hw, tid, "decline", "")
    assert "msg=action_decline" in await act(client, hw, tid, "decline", "немає часу")
    assert await status_of(db, tid) == "created"
    db.expire_all()
    a = (await db.execute(select(TaskAssignment).where(TaskAssignment.task_id == tid))).scalar_one()
    assert a.status == "declined" and a.decline_reason == "немає часу"
    r = await client.post(f"/tasks/{tid}/assignees", data={"user_id": str(w.id)}, headers=ho)  # повторне призначення
    assert "msg=assignee_added" in r.headers["location"] and await status_of(db, tid) == "pending_acceptance"


async def test_report_review_and_rejection(client, seed, db):
    org = await seed.org()
    owner, w = await seed.user(org, role="owner"), await seed.user(org, "В", "Виконавець")
    ho, hw = await seed.web_headers(owner), await seed.web_headers(w)
    tid = await new_task(client, ho, assignee_ids=[str(w.id)], requires_report="1")
    await act(client, hw, tid, "accept")
    assert "err=report_required" in await act(client, hw, tid, "submit", " ")
    assert "msg=action_submit" in await act(client, hw, tid, "submit", "Все зроблено")
    assert await status_of(db, tid) == "in_review"
    assert "err=action_not_allowed" in await act(client, hw, tid, "approve")  # виконавець не підтверджує себе
    assert "err=reason_required" in await act(client, ho, tid, "reject", "")
    await act(client, ho, tid, "reject", "Додайте фото")
    assert await status_of(db, tid) == "in_progress"
    await act(client, hw, tid, "submit", "Додав")
    await act(client, ho, tid, "approve")
    assert await status_of(db, tid) == "done"
    db.expire_all()
    kinds = (await db.execute(select(TaskComment.kind).where(TaskComment.task_id == tid))).scalars().all()
    assert sorted(kinds) == ["decision", "report", "report"]
    await act(client, ho, tid, "reopen")
    assert await status_of(db, tid) == "in_progress"


async def test_cancel_cascades_to_open_subtasks(client, seed, db):
    org = await seed.org()
    owner, w = await seed.user(org, role="owner"), await seed.user(org, "В", "Виконавець")
    ho = await seed.web_headers(owner)
    parent = await new_task(client, ho)
    sub = await new_task(client, ho, parent_task_id=str(parent), title="Підзавдання", assignee_ids=[str(w.id)])
    await act(client, ho, parent, "cancel", "Захід скасовано")
    assert await status_of(db, parent) == "cancelled" and await status_of(db, sub) == "cancelled"
    assert "err=task_closed" in (await client.post(f"/tasks/{sub}/action", data={"action": "reopen"}, headers=ho)).headers["location"]


async def test_deadline_rules_and_timezone(client, seed, db):
    org = await seed.org()
    owner = await seed.user(org, role="owner")
    ho = await seed.web_headers(owner)
    r = await client.post("/tasks", data={"title": "Т", "deadline": "2000-01-01T10:00"}, headers=ho)
    assert r.status_code == 400 and "Дедлайн не може бути в минулому" in r.text
    tid = await new_task(client, ho, deadline="2999-06-01T12:00")  # введено за київським часом
    db.expire_all()
    stored = (await db.execute(select(Task.deadline).where(Task.id == tid))).scalar_one()
    assert (stored.hour, stored.tzinfo is not None) == (9, True)  # літній час: UTC+3
    r = await client.post("/tasks", data={"title": "П", "parent_task_id": str(tid), "deadline": "2999-07-01T12:00"}, headers=ho)
    assert "err=subtask_deadline_after_parent" in r.headers["location"]


async def test_deactivating_member_releases_their_tasks(client, seed, db):
    org = await seed.org()
    owner, w = await seed.user(org, role="owner"), await seed.user(org, "В", "Виконавець")
    key = await seed.api_key(org)
    tid = await new_task(client, await seed.web_headers(owner), assignee_ids=[str(w.id)], curator_id=str(w.id))
    assert await status_of(db, tid) == "pending_acceptance"
    assert (await client.delete(f"/api/integration/v1/members/{w.id}", headers=bearer(key))).status_code == 204
    assert await status_of(db, tid) == "created"
    db.expire_all()
    assert (await db.execute(select(Task.curator_id).where(Task.id == tid))).scalar_one() is None
    assert (await db.execute(select(TaskAssignment.status).where(TaskAssignment.task_id == tid))).scalar_one() == "declined"


async def test_department_with_tasks_cannot_be_deleted(client, seed):
    org = await seed.org()
    owner = await seed.user(org, role="owner")
    d = await seed.dept(org, "Медіа")
    ho = await seed.web_headers(owner)
    await new_task(client, ho, department_id=str(d.id))
    r = await client.post(f"/departments/{d.id}/delete", headers=ho)
    assert "err=department_has_tasks" in r.headers["location"]


async def test_tasks_of_other_organization_are_invisible(client, seed):
    a, b = await seed.org("a"), await seed.org("b")
    owner_a, owner_b = await seed.user(a, role="owner"), await seed.user(b, role="owner")
    tid = await new_task(client, await seed.web_headers(owner_b), title="Чуже")
    ha = await seed.web_headers(owner_a)
    assert (await client.get(f"/tasks/{tid}", headers=ha)).status_code == 404
    assert (await client.post(f"/tasks/{tid}/comments", data={"body": "привіт"}, headers=ha)).status_code == 404
    assert (await client.post(f"/tasks/{tid}/action", data={"action": "cancel"}, headers=ha)).status_code == 404
    assert "Чуже" not in (await client.get("/tasks?scope=managed&status=all", headers=ha)).text


async def test_comments_only_for_those_who_can_see_task(client, seed, db):
    org = await seed.org()
    owner, w, out = await seed.user(org, role="owner"), await seed.user(org, "В", "Виконавець"), await seed.user(org, "С", "Стороння")
    tid = await new_task(client, await seed.web_headers(owner), assignee_ids=[str(w.id)])
    ok = await client.post(f"/tasks/{tid}/comments", data={"body": "Беруся"}, headers=await seed.web_headers(w))
    assert "msg=comment_added" in ok.headers["location"]
    assert (await client.post(f"/tasks/{tid}/comments", data={"body": "хак"}, headers=await seed.web_headers(out))).status_code == 404
    assert "Беруся" in (await client.get(f"/tasks/{tid}", headers=await seed.web_headers(owner))).text


async def test_lists_scopes_and_overdue_filter(client, seed, db):
    org = await seed.org()
    d = await seed.dept(org, "Медіа")
    head = await seed.user(org, "Г", "Л", dept=d, head=True)
    w = await seed.user(org, "В", "Виконавець", dept=d)
    hh, hw = await seed.web_headers(head), await seed.web_headers(w)
    late = await new_task(client, hh, title="Прострочене", assignee_ids=[str(w.id)], deadline=FUTURE)
    await new_task(client, hh, title="Невизначене")
    await db.execute(update(Task).where(Task.id == late).values(deadline=dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=1)))
    await db.commit()
    mine = (await client.get("/tasks", headers=hw)).text
    assert "Прострочене" in mine and "Невизначене" not in mine  # у «Моїх» лише призначене
    managed = (await client.get("/tasks?scope=managed", headers=hh)).text
    assert "Прострочене" in managed and "Невизначене" in managed
    overdue = (await client.get("/tasks?scope=managed&status=overdue", headers=hh)).text
    assert "Прострочене" in overdue and "Невизначене" not in overdue
