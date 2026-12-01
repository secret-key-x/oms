import datetime as dt
import hashlib
import hmac
import json
import re
import uuid

from sqlalchemy import func, select, update

from app.core.config import get_settings
from app.core.db import SessionLocal
from app.core.ratelimit import RateLimiter
from app.models import InboundEndpoint, InboundEvent, Notification, Task, TaskAssignment, User
from app.models.base import utcnow
from app.modules.audit.service import AuditActor
from app.modules.inbound import service as inbound
from app.modules.webhooks import crypto
from tests.integration.test_notifications import events_of

JSON = {"Content-Type": "application/json"}


async def make_endpoint(db, org, rules=None, sig_scheme="none", sig_header="X-Sig", event_source="json:type", dedup_source=None):
    ep, token, secret = await inbound.create_endpoint(db, org.id, "Тест", sig_scheme, sig_header, event_source or "", dedup_source or "", AuditActor())
    for r in rules or []:
        await inbound.add_rule(db, org.id, ep.id, r, AuditActor())
    await db.commit()
    return ep, token, secret


def hook(client, token, payload=None, raw=None, headers=None):
    body = raw if raw is not None else json.dumps(payload, ensure_ascii=False).encode()
    return client.post(f"/hooks/in/{token}", content=body, headers={**JSON, **(headers or {})})


def sign(secret, body: bytes, prefix="sha256=") -> str:
    return prefix + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


async def event_row(db, **where):
    db.expire_all()
    return (await db.execute(select(InboundEvent).order_by(InboundEvent.received_at.desc()))).scalars().first()


async def test_ui_creation_shows_url_and_secret_once_and_stores_only_hash(client, seed, db):
    org = await seed.org()
    owner, member = await seed.user(org, role="owner"), await seed.user(org, "М", "Звичайний")
    ho = await seed.web_headers(owner)
    r = await client.post("/integrations/inbound", data={"name": "GitHub", "sig_scheme": "hmac_sha256", "sig_header": "X-Hub-Signature-256",
                                                          "event_source": "header:X-GitHub-Event", "dedup_source": "header:X-GitHub-Delivery"}, headers=ho)
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    token = re.search(r"https://oms\.test/hooks/in/([A-Za-z0-9_-]+)", r.text).group(1)
    secret = re.search(r"whsec_[A-Za-z0-9_-]+", r.text).group(0)
    row = (await db.execute(select(InboundEndpoint.token_hash, InboundEndpoint.secret_encrypted))).one()
    assert row.token_hash == hashlib.sha256(token.encode()).hexdigest() and token not in row.token_hash
    assert row.secret_encrypted != secret and crypto.decrypt(row.secret_encrypted) == secret
    page = (await client.get("/integrations", headers=ho)).text
    assert token not in page and secret not in page and "/hooks/in/" + token[:6] in page
    assert (await client.post("/integrations/inbound", data={"name": "х"}, headers=await seed.web_headers(member))).status_code == 403
    bad = await client.post("/integrations/inbound", data={"name": "х", "event_source": "body:x"}, headers=ho)
    assert bad.status_code == 200 and "Джерело має вигляд" in bad.text


async def test_receiver_rejects_unknown_inactive_and_wrong_media_type(client, seed, db):
    org = await seed.org()
    ep, token, _ = await make_endpoint(db, org)
    assert (await hook(client, "unknown-token", {"a": 1})).status_code == 404
    r = await client.post(f"/hooks/in/{token}", content=b"a=1", headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert r.status_code == 415
    await db.execute(update(InboundEndpoint).values(is_active=False))
    await db.commit()
    off = await hook(client, token, {"a": 1})
    assert off.status_code == 404 and off.json() == (await hook(client, "unknown-token", {"a": 1})).json()  # вимкнений і невідомий не відрізняються


async def test_signature_is_enforced_and_failed_attempts_are_logged(client, seed, db):
    org = await seed.org()
    ep, token, secret = await make_endpoint(db, org, sig_scheme="hmac_sha256", sig_header="X-Sig")
    body = json.dumps({"type": "ping"}).encode()
    bad = await hook(client, token, raw=body, headers={"X-Sig": "sha256=" + "0" * 64})
    assert bad.status_code == 401 and bad.json()["error"]["code"] == "hook_signature_invalid"
    assert (await hook(client, token, raw=body)).status_code == 401  # без заголовка
    ev = await event_row(db)
    assert ev.status == "failed" and ev.signature_ok is False
    assert (await hook(client, token, raw=body, headers={"X-Sig": sign(secret, body)})).status_code == 202
    body2 = json.dumps({"type": "ping", "n": 2}).encode()
    assert (await hook(client, token, raw=body2, headers={"X-Sig": sign(secret, body2, prefix="")})).status_code == 202  # hex без префікса


async def test_invalid_json_and_oversized_body(client, seed, db, monkeypatch):
    org = await seed.org()
    ep, token, _ = await make_endpoint(db, org)
    r = await hook(client, token, raw=b"this is not json")
    assert r.status_code == 400 and r.json()["error"]["code"] == "hook_json_invalid"
    assert (await hook(client, token, raw=b'"just a string"')).status_code == 400  # лише об'єкт або масив
    monkeypatch.setattr(get_settings(), "inbound_max_body_bytes", 100)
    big = await hook(client, token, raw=json.dumps({"x": "я" * 200}, ensure_ascii=False).encode())
    assert big.status_code == 413
    assert (await db.execute(select(func.count()).select_from(InboundEvent).where(InboundEvent.status == "pending"))).scalar_one() == 0


async def test_duplicate_deliveries_are_not_stored_twice(client, seed, db):
    org = await seed.org()
    ep, token, _ = await make_endpoint(db, org, dedup_source="header:X-Delivery")
    h = {"X-Delivery": "d-1"}
    first = await hook(client, token, {"type": "a"}, headers=h)
    again = await hook(client, token, {"type": "a"}, headers=h)
    assert (first.status_code, again.status_code, again.json()) == (202, 200, {"status": "duplicate"})
    assert (await hook(client, token, {"type": "a"}, headers={"X-Delivery": "d-2"})).status_code == 202
    ep2, token2, _ = await make_endpoint(db, org)  # без id: ідентичність за хешем тіла
    assert (await hook(client, token2, {"type": "x"})).status_code == 202
    assert (await hook(client, token2, {"type": "x"})).status_code == 200
    assert (await hook(client, token2, {"type": "y"})).status_code == 202
    assert (await db.execute(select(func.count()).select_from(InboundEvent))).scalar_one() == 4


async def test_create_task_rule_end_to_end_and_idempotent_reprocessing(client, seed, db):
    org = await seed.org()
    owner = await seed.user(org, role="owner")
    w = await seed.user(org, "В", "Виконавець", tg_id=41, username="worker_41")
    rule = {"event": "alert.*", "action": "create_task", "title": "Збій {{ service.name }} ({{ event }})", "description": "Помилка: {{ error }}",
            "priority": "high", "deadline_hours": 4, "assignee_id": str(w.id)}
    ep, token, _ = await make_endpoint(db, org, [rule])
    r = await hook(client, token, {"type": "alert.fired", "service": {"name": "API"}, "error": "timeout"})
    assert r.status_code == 202
    assert await inbound.run_once(SessionLocal) == 1
    ev = await event_row(db)
    assert ev.status == "processed" and ev.event_type == "alert.fired" and ev.result[0]["ok"] is True
    t = (await db.execute(select(Task.title, Task.description, Task.status, Task.priority, Task.deadline, Task.author_id, Task.system_key))).one()
    assert t.title == "Збій API (alert.fired)" and t.description == "Помилка: timeout"
    assert (t.status, t.priority, t.author_id) == ("pending_acceptance", "high", owner.id)
    assert dt.timedelta(hours=3, minutes=55) < t.deadline - utcnow() < dt.timedelta(hours=4, minutes=5)
    assert (await db.execute(select(TaskAssignment.status).where(TaskAssignment.user_id == w.id))).scalar_one() == "pending"
    assert await events_of(db, w.id) == ["task.assigned"]
    await db.execute(update(InboundEvent).values(status="pending", next_attempt_at=utcnow()))  # повторна обробка тієї ж події
    await db.commit()
    await inbound.run_once(SessionLocal)
    assert (await db.execute(select(func.count()).select_from(Task))).scalar_one() == 1
    assert (await event_row(db)).result[0]["result"] == "already_created"


async def test_notify_rule_audience_and_unmatched_events_are_ignored(client, seed, db):
    org = await seed.org()
    d1, d2 = await seed.dept(org, "Медіа"), await seed.dept(org, "Організаційний")
    owner = await seed.user(org, role="owner")
    m1, m2 = await seed.user(org, "А", "Перший", dept=d1), await seed.user(org, "Б", "Другий", dept=d2)
    rule = {"event": "alert.*", "action": "notify", "title": "Увага: {{ event }}", "text": "Сервіс {{ service }} недоступний", "audience": f"department:{d1.id}"}
    ep, token, _ = await make_endpoint(db, org, [rule])
    await hook(client, token, {"type": "alert.down", "service": "API"})
    await hook(client, token, {"type": "unrelated"})
    assert await inbound.run_once(SessionLocal) == 2
    assert await events_of(db, m1.id) == ["announcement"] and await events_of(db, m2.id) == [] and await events_of(db, owner.id) == []
    body = (await db.execute(select(Notification.body).where(Notification.user_id == m1.id))).scalar_one()
    assert body == "Сервіс API недоступний"
    statuses = sorted((await db.execute(select(InboundEvent.status))).scalars())
    assert statuses == ["ignored", "processed"]
    await db.execute(update(InboundEvent).values(status="pending", next_attempt_at=utcnow()))
    await db.commit()
    await inbound.run_once(SessionLocal)
    assert await events_of(db, m1.id) == ["announcement"]  # сповіщення не дублюється


async def test_configuration_errors_fail_permanently_and_manual_retry_works(client, seed, db):
    org = await seed.org()
    owner = await seed.user(org, role="owner")
    w = await seed.user(org, "В", "Виконавець")
    rule = {"event": "*", "action": "create_task", "title": "Завдання {{ n }}", "assignee_id": str(w.id)}
    ep, token, _ = await make_endpoint(db, org, [rule])
    await db.execute(update(User).where(User.id == w.id).values(is_active=False))
    await db.commit()
    await hook(client, token, {"type": "x", "n": 1})
    await inbound.run_once(SessionLocal)
    ev = await event_row(db)
    assert ev.status == "failed" and "деактивовано" in ev.error and ev.attempts == 1
    assert await inbound.run_once(SessionLocal) == 0  # помилку налаштування не повторюємо автоматично
    await db.execute(update(User).where(User.id == w.id).values(is_active=True))
    await db.commit()
    r = await client.post(f"/integrations/inbound-events/{ev.id}/retry", headers=await seed.web_headers(owner))
    assert "msg=inbound_retried" in r.headers["location"]
    await inbound.run_once(SessionLocal)
    assert (await event_row(db)).status == "processed"
    assert (await db.execute(select(func.count()).select_from(Task))).scalar_one() == 1


async def test_transient_errors_back_off_then_give_up(client, seed, db, monkeypatch):
    org = await seed.org()
    await seed.user(org, role="owner")
    rule = {"event": "*", "action": "notify", "title": "т", "text": "т"}
    ep, token, _ = await make_endpoint(db, org, [rule])
    await hook(client, token, {"type": "x"})

    async def boom(*a, **k):
        raise RuntimeError("db down")

    monkeypatch.setattr(inbound, "_run_action", boom)
    await inbound.run_once(SessionLocal)
    ev = await event_row(db)
    assert (ev.status, ev.attempts) == ("pending", 1) and "RuntimeError" in ev.error
    assert dt.timedelta(seconds=20) < ev.next_attempt_at - utcnow() < dt.timedelta(seconds=40)
    assert await inbound.run_once(SessionLocal) == 0  # ще не час
    await db.execute(update(InboundEvent).values(attempts=4, next_attempt_at=utcnow()))
    await db.commit()
    await inbound.run_once(SessionLocal)
    ev = await event_row(db)
    assert (ev.status, ev.attempts) == ("failed", 5)


async def test_rule_management_rotation_and_tenant_isolation(client, seed, db):
    a, b = await seed.org("a"), await seed.org("b")
    owner_a, owner_b = await seed.user(a, role="owner"), await seed.user(b, role="owner")
    ep, token, _ = await make_endpoint(db, a)
    ha, hb = await seed.web_headers(owner_a), await seed.web_headers(owner_b)
    r = await client.post(f"/integrations/inbound/{ep.id}/rules", data={"event": "push", "action": "notify", "title": "Пуш", "text": "Є зміни"}, headers=ha)
    assert "msg=inbound_rule_added" in r.headers["location"]
    bad = await client.post(f"/integrations/inbound/{ep.id}/rules", data={"action": "create_task", "title": "т", "deadline_hours": "abc"}, headers=ha)
    assert bad.status_code == 400 and "Дедлайн у годинах має бути числом" in bad.text
    db.expire_all()
    assert len((await db.execute(select(InboundEndpoint.rules))).scalar_one()) == 1
    for action in ("toggle", "rotate", "delete", "rules"):
        assert (await client.post(f"/integrations/inbound/{ep.id}/{action}", data={"title": "т", "text": "т"}, headers=hb)).status_code == 404
    rotated = await client.post(f"/integrations/inbound/{ep.id}/rotate", headers=ha)
    new_token = re.search(r"/hooks/in/([A-Za-z0-9_-]+)", rotated.text.split("Адресу змінено")[1] if "Адресу змінено" in rotated.text else rotated.text).group(1)
    assert (await hook(client, token, {"type": "x"})).status_code == 404 and (await hook(client, new_token, {"type": "x"})).status_code == 202
    assert "msg=inbound_rule_removed" in (await client.post(f"/integrations/inbound/{ep.id}/rules/0/delete", headers=ha)).headers["location"]
    assert (await client.post(f"/integrations/inbound/{ep.id}/rules/5/delete", headers=ha)).status_code == 404
    await client.post(f"/integrations/inbound/{ep.id}/delete", headers=ha)
    assert (await db.execute(select(func.count()).select_from(InboundEvent))).scalar_one() == 0  # каскадне видалення журналу


async def test_rate_limit_per_endpoint(client, seed, db, monkeypatch):
    org = await seed.org()
    ep, token, _ = await make_endpoint(db, org)
    monkeypatch.setattr("app.web.routes_hooks._limiter", RateLimiter(limit=2, window_seconds=60))
    codes = [(await hook(client, token, {"type": "x", "n": i})).status_code for i in range(4)]
    assert codes == [202, 202, 429, 429]
