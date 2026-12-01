import uuid

from sqlalchemy import func, select

from app.models import Notification, WebhookDelivery
from app.modules.notifications import service as notif
from tests.integration.test_tasks import act, new_task

FUTURE = "2999-01-01T10:00"


async def events_of(db, user_id) -> list[str]:
    return sorted((await db.execute(select(Notification.event).where(Notification.user_id == user_id))).scalars())


async def payloads(db) -> list[dict]:
    return list((await db.execute(select(WebhookDelivery.payload).order_by(WebhookDelivery.created_at))).scalars())


async def test_assignment_notifies_in_app_and_via_webhook(client, seed, db):
    org = await seed.org()
    owner = await seed.user(org, role="owner")
    w = await seed.user(org, "В", "Виконавець", tg_id=777, username="worker_one")
    await seed.endpoint(org)
    tid = await new_task(client, await seed.web_headers(owner), title="Підготувати анонс", assignee_ids=[str(w.id)], deadline=FUTURE)
    assert await events_of(db, w.id) == ["task.assigned"]
    assert await events_of(db, owner.id) == []  # про власні дії не сповіщаємо
    (p,) = await payloads(db)
    assert p["type"] == "task.assigned" and p["version"] == 1
    assert p["recipient"]["telegram_id"] == 777 and p["recipient"]["telegram_linked"] is True
    assert "Підготувати анонс" in p["message"]["text"] and "01.01.2999" in p["message"]["text"]
    assert p["message"]["url"] == f"https://oms.test/tasks/{tid}"
    assert p["data"]["task"]["id"] == str(tid) and p["data"]["actor"]["name"] == "Тест Іван"


async def test_webhook_only_for_linked_and_unmuted_but_inapp_for_everyone(client, seed, db):
    org = await seed.org()
    owner = await seed.user(org, role="owner")
    linked = await seed.user(org, "Л", "Лінк", tg_id=1, username="linked_user")
    unlinked = await seed.user(org, "А", "Анлінк")
    muted = await seed.user(org, "М", "Мют", tg_id=3, username="muted_user")
    await notif.set_bot_enabled(db, org.id, muted.id, False)
    await db.commit()
    await seed.endpoint(org)
    ho = await seed.web_headers(owner)
    for u in (linked, unlinked, muted):
        await new_task(client, ho, title=f"Для {u.last_name}", assignee_ids=[str(u.id)])
        assert await events_of(db, u.id) == ["task.assigned"]  # внутрішнє сповіщення є в усіх
    names = [p["recipient"]["name"] for p in await payloads(db)]
    assert names == ["Л Лінк"]
    await seed.endpoint(org, name="Усім", url="https://other.example.com/h", only_linked=False)
    await new_task(client, ho, title="Ще одне", assignee_ids=[str(unlinked.id)])
    extra = [p for p in await payloads(db) if p["recipient"]["name"] == "А Анлінк"]
    assert len(extra) == 1 and extra[0]["recipient"]["telegram_id"] is None and extra[0]["recipient"]["telegram_linked"] is False


async def test_event_filter_and_task_lifecycle_recipients(client, seed, db):
    org = await seed.org()
    owner = await seed.user(org, role="owner")
    w = await seed.user(org, "В", "Виконавець", tg_id=5, username="worker_five")
    await seed.endpoint(org, events=["task.approved"])
    ho, hw = await seed.web_headers(owner), await seed.web_headers(w)
    tid = await new_task(client, ho, assignee_ids=[str(w.id)])
    assert await payloads(db) == []  # task.assigned не входить у фільтр
    await act(client, hw, tid, "accept")
    await act(client, hw, tid, "submit")
    assert await events_of(db, owner.id) == ["task.accepted", "task.submitted"]
    await act(client, ho, tid, "approve")
    assert await events_of(db, w.id) == ["task.approved", "task.assigned"]
    assert [p["type"] for p in await payloads(db)] == ["task.approved"]


async def test_decline_and_help_reach_managers_with_reason(client, seed, db):
    org = await seed.org()
    owner, w = await seed.user(org, role="owner"), await seed.user(org, "В", "Виконавець")
    ho, hw = await seed.web_headers(owner), await seed.web_headers(w)
    tid = await new_task(client, ho, assignee_ids=[str(w.id)])
    await act(client, hw, tid, "decline", "немає часу")
    texts = (await db.execute(select(Notification.body).where(Notification.user_id == owner.id, Notification.event == "task.declined"))).scalars().all()
    assert len(texts) == 1 and "немає часу" in texts[0] and "Виконавець В" in texts[0]


async def test_dedup_key_prevents_duplicates(seed, db):
    org = await seed.org()
    w = await seed.user(org, "В", "Виконавець", tg_id=9, username="worker_nine")
    await seed.endpoint(org)
    args = dict(title="Т", text="Текст", link="/notifications", data={}, dedup_key="k1")
    assert await notif.emit(db, org.id, "announcement", {w.id}, **args) == 1
    await db.commit()
    assert await notif.emit(db, org.id, "announcement", {w.id}, **args) == 0
    await db.commit()
    assert (await db.execute(select(func.count()).select_from(Notification))).scalar_one() == 1
    assert (await db.execute(select(func.count()).select_from(WebhookDelivery))).scalar_one() == 1


async def test_notification_inbox_read_flow_and_privacy(client, seed, db):
    org = await seed.org()
    owner, w, other = await seed.user(org, role="owner"), await seed.user(org, "В", "Виконавець"), await seed.user(org, "І", "Інший")
    tid = await new_task(client, await seed.web_headers(owner), title="Анонс", assignee_ids=[str(w.id)])
    hw = await seed.web_headers(w)
    assert "Нове завдання" in (await client.get("/notifications", headers=hw)).text
    assert 'class="count">1<' in (await client.get("/", headers=hw)).text
    nid = (await db.execute(select(Notification.id).where(Notification.user_id == w.id))).scalar_one()
    assert (await client.post(f"/notifications/{nid}/open", headers=await seed.web_headers(other))).status_code == 404
    r = await client.post(f"/notifications/{nid}/open", headers=hw)
    assert r.status_code == 303 and r.headers["location"] == f"/tasks/{tid}"
    assert 'class="count"' not in (await client.get("/", headers=hw)).text
    await notif.emit(db, org.id, "announcement", {w.id}, title="Ще", text="т", link="/notifications", data={})
    await db.commit()
    assert "Позначити все прочитаним" in (await client.get("/notifications", headers=hw)).text
    await client.post("/notifications/read-all", headers=hw)
    assert await notif.unread_count(db, org.id, w.id) == 0


async def test_announcement_scopes_and_permissions(client, seed, db):
    org = await seed.org()
    d1, d2 = await seed.dept(org, "Медіа"), await seed.dept(org, "Організаційний")
    owner = await seed.user(org, role="owner")
    head1 = await seed.user(org, "Г", "Голова", dept=d1, head=True)
    m1, m2, free = await seed.user(org, "А", "Перший", dept=d1), await seed.user(org, "Б", "Другий", dept=d2), await seed.user(org, "В", "Вільний")
    ho, hh, hm = [await seed.web_headers(u) for u in (owner, head1, m1)]

    r = await client.post("/announcements", data={"title": "Збори", "text": "О 18:00"}, headers=ho)
    assert "msg=announcement_sent" in r.headers["location"]
    for u in (head1, m1, m2, free):
        assert await events_of(db, u.id) == ["announcement"]
    assert await events_of(db, owner.id) == []  # автор не отримує власне оголошення

    await client.post("/announcements", data={"title": "Медіа", "text": "Лише відділу"}, headers=hh)  # відділ за замовчуванням свій
    assert await events_of(db, m1.id) == ["announcement", "announcement"]
    assert await events_of(db, m2.id) == ["announcement"]
    assert (await client.post("/announcements", data={"title": "Т", "text": "т", "department_id": str(d2.id)}, headers=hh)).status_code == 403
    assert (await client.post("/announcements", data={"title": "Т", "text": "т"}, headers=hm)).status_code == 403
    assert (await client.get("/announcements", headers=hm)).status_code == 403
    bad = await client.post("/announcements", data={"title": "", "text": "т"}, headers=ho)
    assert bad.status_code == 400 and "Вкажіть заголовок" in bad.text


async def test_bot_toggle_and_settings_page(client, seed, db):
    org = await seed.org()
    w = await seed.user(org, "В", "Виконавець", tg_id=11, username="worker_eleven")
    hw = await seed.web_headers(w)
    assert 'name="bot_enabled" value="1" checked' in (await client.get("/settings", headers=hw)).text
    await client.post("/settings/notifications", data={}, headers=hw)  # чекбокс знято
    assert await notif.get_bot_enabled(db, org.id, w.id) is False
    assert 'name="bot_enabled" value="1" checked' not in (await client.get("/settings", headers=hw)).text
    await client.post("/settings/notifications", data={"bot_enabled": "1"}, headers=hw)
    assert await notif.get_bot_enabled(db, org.id, w.id) is True
