"""Доставка вихідних webhook: черга в PostgreSQL (SKIP LOCKED), підпис, повтори з затримкою."""
import datetime as dt
import json
import logging
import time

import httpx
from sqlalchemy import select, update

from app.core.config import get_settings
from app.core.errors import DomainError
from app.models import WebhookDelivery, WebhookEndpoint
from app.models.base import utcnow
from app.modules.webhooks import crypto
from app.modules.webhooks.outcome import decide_outcome
from app.modules.webhooks.signing import sign
from app.modules.webhooks.urls import check_destination

log = logging.getLogger("oms.webhooks")
VISIBILITY_TIMEOUT = dt.timedelta(minutes=2)  # якщо воркер впаде під час відправки, запис знову стане доступним


async def claim_batch(session_factory, limit: int = 20) -> list[dict]:
    """Захоплює пачку готових доставок: збільшує лічильник спроб і відсуває наступну спробу."""
    async with session_factory() as s:
        now = utcnow()
        rows = list((await s.execute(
            select(WebhookDelivery)
            .where(WebhookDelivery.status == "pending", WebhookDelivery.next_attempt_at <= now)
            .order_by(WebhookDelivery.next_attempt_at).limit(limit).with_for_update(skip_locked=True))).scalars())
        claimed = []
        for d in rows:
            d.attempts += 1
            d.next_attempt_at = now + VISIBILITY_TIMEOUT
            claimed.append({"id": d.id, "endpoint_id": d.endpoint_id, "event": d.event, "event_id": d.event_id,
                            "payload": d.payload, "attempts": d.attempts})
        await s.commit()
        return claimed


async def _finalize(session_factory, delivery_id, status: str, delay: int | None, code: int | None, error: str | None) -> None:
    async with session_factory() as s:
        values: dict = {"status": status, "last_status_code": code, "last_error": (error or None) and error[:300]}
        if status == "delivered":
            values["delivered_at"] = utcnow()
        if status == "pending" and delay is not None:
            values["next_attempt_at"] = utcnow() + dt.timedelta(seconds=delay)
        await s.execute(update(WebhookDelivery).where(WebhookDelivery.id == delivery_id).values(**values))
        await s.commit()


async def deliver_one(session_factory, client: httpx.AsyncClient, row: dict) -> None:
    settings = get_settings()
    async with session_factory() as s:
        ep = (await s.execute(select(WebhookEndpoint).where(WebhookEndpoint.id == row["endpoint_id"]))).scalar_one_or_none()
    if ep is None or not ep.is_active:
        await _finalize(session_factory, row["id"], "failed", None, None, "Webhook вимкнено або видалено")
        return
    try:
        secret = crypto.decrypt(ep.secret_encrypted)
    except DomainError as e:
        await _finalize(session_factory, row["id"], "failed", None, None, e.message)
        return
    try:
        await check_destination(ep.url, settings.webhook_allow_private)  # захист від SSRF перед кожною відправкою
    except ValueError as e:
        await _finalize(session_factory, row["id"], "failed", None, None, str(e))
        return
    body = json.dumps(row["payload"], ensure_ascii=False, separators=(",", ":")).encode()
    ts = int(time.time())
    headers = {
        "Content-Type": "application/json", "User-Agent": "OMS-Webhook/1", "X-OMS-Event": row["event"],
        "X-OMS-Event-Id": str(row["event_id"]), "X-OMS-Delivery": str(row["id"]), "X-OMS-Attempt": str(row["attempts"]),
        "X-OMS-Timestamp": str(ts), "X-OMS-Signature": sign(secret, ts, body),
    }
    code: int | None = None
    error: str | None = None
    try:
        resp = await client.post(ep.url, content=body, headers=headers, timeout=settings.webhook_timeout_seconds)
        code = resp.status_code
        if not 200 <= code < 300:
            error = f"HTTP {code}"
    except httpx.HTTPError as e:
        error = f"{type(e).__name__}: {e}"
    status, delay = decide_outcome(row["attempts"], code)
    await _finalize(session_factory, row["id"], status, delay, code, error)
    if status != "delivered":
        log.warning("webhook %s: %s (спроба %s, далі: %s)", row["id"], error, row["attempts"], status)


async def run_once(session_factory, client: httpx.AsyncClient, limit: int = 20) -> int:
    rows = await claim_batch(session_factory, limit)
    for row in rows:
        try:
            await deliver_one(session_factory, client, row)
        except Exception:  # одна несправна доставка не повинна зупиняти решту
            log.exception("webhook %s: непередбачена помилка", row["id"])
    return len(rows)
