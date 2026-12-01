import datetime as dt
import json
import re
import uuid

import httpx
from sqlalchemy import func, select, update

from app.core.config import get_settings
from app.core.db import SessionLocal
from app.models import AuditLog, WebhookDelivery, WebhookEndpoint
from app.models.base import utcnow
from app.modules.audit.service import AuditActor
from app.modules.webhooks import crypto, delivery, signing
from app.modules.webhooks import service as webhooks


def client_for(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=False)


async def make_ping(seed, db, org, owner, **ep_kwargs):
    ep, secret = await seed.endpoint(org, **ep_kwargs)
    await webhooks.send_ping(db, org.id, ep.id, owner.id, AuditActor())
    await db.commit()
    return ep, secret


async def state(db, endpoint_id):
    db.expire_all()
    return (await db.execute(select(WebhookDelivery).where(WebhookDelivery.endpoint_id == endpoint_id))).scalar_one()


async def test_delivery_is_signed_and_marked_delivered(seed, db):
    org = await seed.org()
    owner = await seed.user(org, role="owner")
    ep, secret = await make_ping(seed, db, org, owner)
    seen = {}

    def handler(req: httpx.Request):
        seen["req"] = req
        return httpx.Response(200, json={"ok": True})

    async with client_for(handler) as c:
        assert await delivery.run_once(SessionLocal, c) == 1
    req = seen["req"]
    assert str(req.url) == "https://bot.example.com/hook" and req.method == "POST"
    assert signing.verify(secret, req.headers["X-OMS-Timestamp"], req.headers["X-OMS-Signature"], req.content)
    body = json.loads(req.content)
    assert body["type"] == "ping" and req.headers["X-OMS-Event"] == "ping" and req.headers["X-OMS-Attempt"] == "1"
    assert req.headers["X-OMS-Event-Id"] == body["id"]
    d = await state(db, ep.id)
    assert (d.status, d.attempts, d.last_status_code) == ("delivered", 1, 200) and d.delivered_at is not None


async def test_server_error_is_retried_with_backoff_not_immediately(seed, db):
    org = await seed.org()
    owner = await seed.user(org, role="owner")
    ep, _ = await make_ping(seed, db, org, owner)
    async with client_for(lambda r: httpx.Response(500)) as c:
        assert await delivery.run_once(SessionLocal, c) == 1
        d = await state(db, ep.id)
        assert (d.status, d.attempts, d.last_status_code, d.last_error) == ("pending", 1, 500, "HTTP 500")
        assert dt.timedelta(seconds=20) < d.next_attempt_at - utcnow() < dt.timedelta(seconds=40)
        assert await delivery.run_once(SessionLocal, c) == 0  # ще не час
    await db.execute(update(WebhookDelivery).values(next_attempt_at=utcnow()))
    await db.commit()
    async with client_for(lambda r: httpx.Response(200)) as c:
        assert await delivery.run_once(SessionLocal, c) == 1
    d = await state(db, ep.id)
    assert (d.status, d.attempts) == ("delivered", 2)


async def test_client_error_fails_permanently_and_network_error_retries(seed, db):
    org = await seed.org()
    owner = await seed.user(org, role="owner")
    ep, _ = await make_ping(seed, db, org, owner)
    async with client_for(lambda r: httpx.Response(404)) as c:
        await delivery.run_once(SessionLocal, c)
    d = await state(db, ep.id)
    assert (d.status, d.attempts, d.last_status_code) == ("failed", 1, 404)

    ep2, _ = await make_ping(seed, db, org, owner, url="https://down.example.com/hook", name="Другий")

    def boom(req):
        raise httpx.ConnectError("connection refused")

    async with client_for(boom) as c:
        await delivery.run_once(SessionLocal, c)
    d2 = await state(db, ep2.id)
    assert d2.status == "pending" and d2.last_status_code is None and "ConnectError" in d2.last_error


async def test_gives_up_after_max_attempts(seed, db):
    org = await seed.org()
    owner = await seed.user(org, role="owner")
    ep, _ = await make_ping(seed, db, org, owner)
    await db.execute(update(WebhookDelivery).values(attempts=7))
    await db.commit()
    async with client_for(lambda r: httpx.Response(503)) as c:
        await delivery.run_once(SessionLocal, c)
    d = await state(db, ep.id)
    assert (d.status, d.attempts) == ("failed", 8)


async def test_claimed_delivery_is_invisible_to_other_workers(seed, db):
    org = await seed.org()
    owner = await seed.user(org, role="owner")
    await make_ping(seed, db, org, owner)
    assert len(await delivery.claim_batch(SessionLocal)) == 1
    assert await delivery.claim_batch(SessionLocal) == []  # якщо воркер впаде, запис повернеться після тайм-ауту


async def test_disabled_endpoint_fails_delivery_without_request(seed, db):
    org = await seed.org()
    owner = await seed.user(org, role="owner")
    ep, _ = await make_ping(seed, db, org, owner)
    await db.execute(update(WebhookEndpoint).values(is_active=False))
    await db.commit()
    called = []
    async with client_for(lambda r: called.append(r) or httpx.Response(200)) as c:
        await delivery.run_once(SessionLocal, c)
    d = await state(db, ep.id)
    assert d.status == "failed" and "вимкнено" in d.last_error and not called


async def test_internal_addresses_are_blocked_at_delivery_time(seed, db, monkeypatch):
    org = await seed.org()
    owner = await seed.user(org, role="owner")
    ep, _ = await make_ping(seed, db, org, owner, url="http://127.0.0.1:9/hook")
    monkeypatch.setattr(get_settings(), "webhook_allow_private", False)
    called = []
    async with client_for(lambda r: called.append(r) or httpx.Response(200)) as c:
        await delivery.run_once(SessionLocal, c)
    d = await state(db, ep.id)
    assert d.status == "failed" and "внутрішн" in d.last_error and not called


async def test_ui_creates_endpoint_with_encrypted_secret_shown_once(client, seed, db):
    org = await seed.org()
    owner, member = await seed.user(org, role="owner"), await seed.user(org, "М", "Звичайний")
    ho = await seed.web_headers(owner)
    r = await client.post("/integrations/webhooks", data={"name": "Мій бот", "url": "https://bot.example.com/oms",
                                                          "events": ["task.assigned", "bogus.event"], "only_linked": "1"}, headers=ho)
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    secret = re.search(r"whsec_[A-Za-z0-9_-]+", r.text).group(0)
    row = (await db.execute(select(WebhookEndpoint.secret_encrypted, WebhookEndpoint.events))).one()
    assert row.secret_encrypted != secret and secret not in row.secret_encrypted
    assert crypto.decrypt(row.secret_encrypted) == secret
    assert row.events == ["task.assigned"]  # невідомі події відкидаються
    assert secret not in (await client.get("/integrations", headers=ho)).text
    assert (await client.post("/integrations/webhooks", data={"name": "х", "url": "https://x.example.com"}, headers=await seed.web_headers(member))).status_code == 403
    assert (await client.get("/integrations", headers=await seed.web_headers(member))).status_code == 403


async def test_ui_rejects_bad_and_internal_urls(client, seed, monkeypatch):
    org = await seed.org()
    ho = await seed.web_headers(await seed.user(org, role="owner"))
    bad = await client.post("/integrations/webhooks", data={"name": "х", "url": "ftp://x.example.com/a"}, headers=ho)
    assert bad.status_code == 200 and "http:// або https://" in bad.text and "ftp://x.example.com/a" in bad.text
    monkeypatch.setattr(get_settings(), "webhook_allow_private", False)
    internal = await client.post("/integrations/webhooks", data={"name": "х", "url": "http://127.0.0.1/hook"}, headers=ho)
    assert "внутрішню мережу" in internal.text


async def test_ui_ping_toggle_retry_delete_and_tenant_isolation(client, seed, db):
    a, b = await seed.org("a"), await seed.org("b")
    owner_a, owner_b = await seed.user(a, role="owner"), await seed.user(b, role="owner")
    ep, _ = await seed.endpoint(a)
    ha, hb = await seed.web_headers(owner_a), await seed.web_headers(owner_b)
    for action in ("ping", "toggle", "delete"):
        assert (await client.post(f"/integrations/webhooks/{ep.id}/{action}", headers=hb)).status_code == 404  # чужий webhook
    assert "msg=webhook_ping" in (await client.post(f"/integrations/webhooks/{ep.id}/ping", headers=ha)).headers["location"]
    d = await state(db, ep.id)
    assert d.event == "ping" and d.status == "pending"
    await db.execute(update(WebhookDelivery).values(status="failed", attempts=8, last_error="HTTP 500"))
    await db.commit()
    assert (await client.post(f"/integrations/deliveries/{d.id}/retry", headers=hb)).status_code == 404
    await client.post(f"/integrations/deliveries/{d.id}/retry", headers=ha)
    d = await state(db, ep.id)
    assert (d.status, d.attempts) == ("pending", 0)
    await client.post(f"/integrations/webhooks/{ep.id}/toggle", headers=ha)
    db.expire_all()
    assert (await db.execute(select(WebhookEndpoint.is_active))).scalar_one() is False
    await client.post(f"/integrations/webhooks/{ep.id}/delete", headers=ha)
    assert (await db.execute(select(func.count()).select_from(WebhookDelivery))).scalar_one() == 0  # каскадне видалення
    actions = set((await db.execute(select(AuditLog.action))).scalars())
    assert {"webhook.created", "webhook.ping", "webhook.toggled", "webhook.deleted"} <= actions
