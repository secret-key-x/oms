import datetime as dt
import logging
import uuid
from urllib.parse import urlsplit

from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import DomainError
from app.models import PushDelivery, PushSubscription
from app.models.base import utcnow
from app.modules.push import sender as default_sender
from app.modules.webhooks.outcome import decide_outcome

log = logging.getLogger("oms.push")
VISIBILITY_TIMEOUT = dt.timedelta(minutes=2)
MAX_PER_USER = 10


def push_configured() -> bool:
    s = get_settings()
    return bool(s.vapid_private_key and s.vapid_public_key)


def _validate(endpoint: str, p256dh: str, auth: str) -> None:
    parts = urlsplit(endpoint or "")
    if parts.scheme != "https" or not parts.hostname or len(endpoint) > 600:
        raise DomainError("invalid_input", 400, "Некоректна адреса підписки")
    if not (20 <= len(p256dh or "") <= 200 and 8 <= len(auth or "") <= 100):
        raise DomainError("invalid_input", 400, "Некоректні ключі підписки")


async def subscribe(session: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID, endpoint: str, p256dh: str, auth: str,
                    user_agent: str | None) -> None:
    _validate(endpoint, p256dh, auth)
    sub = (await session.execute(select(PushSubscription).where(PushSubscription.endpoint == endpoint))).scalar_one_or_none()
    if sub is not None:  # той самий браузер: переприв'язуємо до поточної людини й оновлюємо ключі
        sub.organization_id, sub.user_id, sub.p256dh, sub.auth = org_id, user_id, p256dh, auth
        return
    count = len((await session.execute(select(PushSubscription.id).where(
        PushSubscription.organization_id == org_id, PushSubscription.user_id == user_id))).all())
    if count >= MAX_PER_USER:
        raise DomainError("invalid_input", 409, "Забагато підключених пристроїв. Вимкніть непотрібні.")
    session.add(PushSubscription(organization_id=org_id, user_id=user_id, endpoint=endpoint, p256dh=p256dh, auth=auth,
                                 user_agent=(user_agent or "")[:200] or None))


async def unsubscribe(session: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID, endpoint: str) -> None:
    await session.execute(delete(PushSubscription).where(
        PushSubscription.organization_id == org_id, PushSubscription.user_id == user_id, PushSubscription.endpoint == endpoint))


async def subscription_count(session: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID) -> int:
    return len((await session.execute(select(PushSubscription.id).where(
        PushSubscription.organization_id == org_id, PushSubscription.user_id == user_id))).all())


async def enqueue(session: AsyncSession, org_id: uuid.UUID, recipients: dict[uuid.UUID, uuid.UUID], title: str, body: str,
                  url: str | None) -> int:
    """recipients: {user_id: event_id}. Для кожного пристрою людини ставимо доставку в чергу (дублі відсікає unique)."""
    if not recipients or not push_configured():
        return 0
    subs = (await session.execute(select(PushSubscription).where(
        PushSubscription.organization_id == org_id, PushSubscription.user_id.in_(list(recipients))))).scalars().all()
    now, n = utcnow(), 0
    for sub in subs:
        event_id = recipients[sub.user_id]
        payload = {"title": title[:100], "body": body[:180], "url": url if url and url.startswith("/") else "/", "tag": str(event_id)}
        res = await session.execute(
            pg_insert(PushDelivery).values(id=uuid.uuid4(), organization_id=org_id, subscription_id=sub.id, event_id=event_id,
                                           payload=payload, status="pending", attempts=0, next_attempt_at=now, created_at=now)
            .on_conflict_do_nothing(constraint="uq_push_deliveries_event").returning(PushDelivery.id))
        n += 1 if res.first() else 0
    return n


async def claim_batch(session_factory, limit: int = 20) -> list[dict]:
    async with session_factory() as s:
        now = utcnow()
        rows = list((await s.execute(
            select(PushDelivery).where(PushDelivery.status == "pending", PushDelivery.next_attempt_at <= now)
            .order_by(PushDelivery.next_attempt_at).limit(limit).with_for_update(skip_locked=True))).scalars())
        claimed = []
        for d in rows:
            d.attempts += 1
            d.next_attempt_at = now + VISIBILITY_TIMEOUT
            claimed.append({"id": d.id, "subscription_id": d.subscription_id, "payload": d.payload, "attempts": d.attempts})
        await s.commit()
        return claimed


async def _finalize(session_factory, row: dict, status: str, delay: int | None, code: int | None, error: str | None,
                    drop_subscription: bool) -> None:
    async with session_factory() as s:
        values: dict = {"status": status, "last_status_code": code, "last_error": (error or None) and error[:300]}
        if status == "pending" and delay is not None:
            values["next_attempt_at"] = utcnow() + dt.timedelta(seconds=delay)
        await s.execute(update(PushDelivery).where(PushDelivery.id == row["id"]).values(**values))
        if drop_subscription:  # 404/410: браузер більше не приймає push, підписка мертва
            await s.execute(delete(PushSubscription).where(PushSubscription.id == row["subscription_id"]))
        elif status == "delivered":
            await s.execute(update(PushSubscription).where(PushSubscription.id == row["subscription_id"]).values(last_success_at=utcnow()))
        await s.commit()


async def deliver_one(session_factory, row: dict, send=None) -> None:
    send = send or default_sender.send_web_push
    async with session_factory() as s:
        sub = (await s.execute(select(PushSubscription).where(PushSubscription.id == row["subscription_id"]))).scalar_one_or_none()
    if sub is None:
        await _finalize(session_factory, row, "failed", None, None, "Підписку видалено", False)
        return
    info = {"endpoint": sub.endpoint, "keys": {"p256dh": sub.p256dh, "auth": sub.auth}}
    try:
        code, error = await send(info, row["payload"])
    except Exception as e:  # збій бібліотеки або мережі: повторимо
        code, error = None, f"{type(e).__name__}: {e}"
    status, delay = decide_outcome(row["attempts"], code)
    await _finalize(session_factory, row, status, delay, code, error if status != "delivered" else None, code in (404, 410))


async def run_once(session_factory, send=None, limit: int = 20) -> int:
    if not push_configured():
        return 0
    rows = await claim_batch(session_factory, limit)
    for row in rows:
        try:
            await deliver_one(session_factory, row, send)
        except Exception:
            log.exception("push %s: непередбачена помилка", row["id"])
    return len(rows)
