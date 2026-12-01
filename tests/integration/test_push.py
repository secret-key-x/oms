import httpx
from sqlalchemy import func, select

from app.core.config import get_settings
from app.core.db import SessionLocal
from app.models import PushDelivery, PushSubscription
from app.modules.push import service as push
from tests.integration.test_tasks import new_task

KEYS = {"p256dh": "B" * 87, "auth": "a" * 22}


def sub_json(endpoint="https://push.example.com/send/abc"):
    return {"endpoint": endpoint, "expirationTime": None, "keys": KEYS}


def enable(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "vapid_private_key", "private")
    monkeypatch.setattr(s, "vapid_public_key", "public-key")


async def count(db, model):
    return (await db.execute(select(func.count()).select_from(model))).scalar_one()


async def test_config_reports_disabled_and_enabled(client, seed, monkeypatch):
    org = await seed.org()
    h = await seed.web_headers(await seed.user(org, "В", "Виконавець"))
    off = (await client.get("/push/config", headers=h)).json()
    assert off == {"enabled": False, "public_key": None, "subscriptions": 0}
    enable(monkeypatch)
    on = (await client.get("/push/config", headers=h)).json()
    assert on["enabled"] is True and on["public_key"] == "public-key"


async def test_subscribe_validation_csrf_and_ownership(client, seed, db, monkeypatch):
    enable(monkeypatch)
    org = await seed.org()
    u1, u2 = await seed.user(org, "А", "Перший"), await seed.user(org, "Б", "Другий")
    h1, h2 = await seed.web_headers(u1), await seed.web_headers(u2)
    no_csrf = await client.post("/push/subscribe", json=sub_json(), headers={"Cookie": h1["Cookie"]})
    assert no_csrf.status_code == 403
    assert (await client.post("/push/subscribe", json=sub_json(), headers=h1)).status_code == 200
    assert (await client.post("/push/subscribe", json=sub_json(), headers=h1)).status_code == 200  # повтор не створює дубль
    assert await count(db, PushSubscription) == 1
    bad = await client.post("/push/subscribe", json=sub_json("http://insecure.example.com/x"), headers=h1)
    assert bad.status_code == 400 and bad.json()["error"]["code"] == "invalid_input"
    short = await client.post("/push/subscribe", json={"endpoint": "https://push.example.com/y", "keys": {"p256dh": "x", "auth": "y"}}, headers=h1)
    assert short.status_code == 400
    await client.post("/push/unsubscribe", json={"endpoint": "https://push.example.com/send/abc"}, headers=h2)  # чужа підписка
    assert await count(db, PushSubscription) == 1
    await client.post("/push/unsubscribe", json={"endpoint": "https://push.example.com/send/abc"}, headers=h1)
    assert await count(db, PushSubscription) == 0


async def test_notification_enqueues_push_only_for_subscribed_users_when_configured(client, seed, db, monkeypatch):
    org = await seed.org()
    owner = await seed.user(org, role="owner")
    w, other = await seed.user(org, "В", "Підписаний"), await seed.user(org, "І", "Без підписки")
    hw, ho = await seed.web_headers(w), await seed.web_headers(owner)
    await client.post("/push/subscribe", json=sub_json(), headers=hw)  # налаштування ще вимкнені: підписка зберігається
    await new_task(client, ho, assignee_ids=[str(w.id)])
    assert await count(db, PushDelivery) == 0  # без VAPID у чергу нічого не ставимо
    enable(monkeypatch)
    tid = await new_task(client, ho, title="Анонс", assignee_ids=[str(w.id), str(other.id)])
    (payload,) = (await db.execute(select(PushDelivery.payload))).scalars().all()
    assert payload["title"] == "Нове завдання" and payload["url"] == f"/tasks/{tid}" and "Анонс" in payload["body"]


async def prepared_delivery(client, seed, db, monkeypatch):
    enable(monkeypatch)
    org = await seed.org()
    owner, w = await seed.user(org, role="owner"), await seed.user(org, "В", "Виконавець")
    await client.post("/push/subscribe", json=sub_json(), headers=await seed.web_headers(w))
    await new_task(client, await seed.web_headers(owner), assignee_ids=[str(w.id)])


async def test_delivery_success_marks_subscription_alive(client, seed, db, monkeypatch):
    await prepared_delivery(client, seed, db, monkeypatch)
    sent = []

    async def fake(info, payload):
        sent.append((info, payload))
        return 201, None

    assert await push.run_once(SessionLocal, send=fake) == 1
    assert sent[0][0]["endpoint"] == "https://push.example.com/send/abc" and sent[0][0]["keys"] == KEYS
    db.expire_all()
    assert (await db.execute(select(PushDelivery.status))).scalar_one() == "delivered"
    assert (await db.execute(select(PushSubscription.last_success_at))).scalar_one() is not None
    assert await push.run_once(SessionLocal, send=fake) == 0


async def test_gone_subscription_is_removed_and_server_errors_retry(client, seed, db, monkeypatch):
    await prepared_delivery(client, seed, db, monkeypatch)

    async def server_error(info, payload):
        return 500, "boom"

    await push.run_once(SessionLocal, send=server_error)
    db.expire_all()
    d = (await db.execute(select(PushDelivery))).scalar_one()
    assert (d.status, d.attempts, d.last_status_code) == ("pending", 1, 500)

    async def crash(info, payload):
        raise RuntimeError("library failed")

    from sqlalchemy import update
    from app.models.base import utcnow
    await db.execute(update(PushDelivery).values(next_attempt_at=utcnow()))
    await db.commit()
    await push.run_once(SessionLocal, send=crash)
    db.expire_all()
    d = (await db.execute(select(PushDelivery))).scalar_one()
    assert d.status == "pending" and d.attempts == 2 and "RuntimeError" in d.last_error

    async def gone(info, payload):
        return 410, "gone"

    await db.execute(update(PushDelivery).values(next_attempt_at=utcnow()))
    await db.commit()
    await push.run_once(SessionLocal, send=gone)
    assert await count(db, PushSubscription) == 0 and await count(db, PushDelivery) == 0  # підписку видалено, доставки каскадно


async def test_worker_does_nothing_when_push_is_not_configured(seed, db):
    assert await push.run_once(SessionLocal) == 0
