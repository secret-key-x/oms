import secrets
import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import DomainError
from app.models import User, WebhookDelivery, WebhookEndpoint
from app.models.base import utcnow
from app.modules.audit import service as audit
from app.modules.audit.service import AuditActor
from app.modules.notifications import events
from app.modules.webhooks import crypto
from app.modules.webhooks.urls import check_destination, validate_url_syntax

MAX_ENDPOINTS = 10


async def _get(session: AsyncSession, org_id: uuid.UUID, endpoint_id: uuid.UUID) -> WebhookEndpoint:
    ep = (await session.execute(select(WebhookEndpoint).where(
        WebhookEndpoint.organization_id == org_id, WebhookEndpoint.id == endpoint_id,
        WebhookEndpoint.direction == "out"))).scalar_one_or_none()
    if ep is None:
        raise DomainError("not_found", 404)
    return ep


async def create_endpoint(session: AsyncSession, org_id: uuid.UUID, name: str, url: str, selected_events: list[str],
                          only_linked: bool, actor: AuditActor) -> tuple[WebhookEndpoint, str]:
    name = " ".join((name or "").split())
    if not name or len(name) > 100:
        raise DomainError("invalid_input")
    count = (await session.execute(select(func.count()).select_from(WebhookEndpoint).where(
        WebhookEndpoint.organization_id == org_id, WebhookEndpoint.direction == "out"))).scalar_one()
    if count >= MAX_ENDPOINTS:
        raise DomainError("too_many_webhooks", 409)
    try:
        url = validate_url_syntax(url)
        await check_destination(url, get_settings().webhook_allow_private)
    except ValueError as e:
        raise DomainError("webhook_url_invalid", 400, str(e))
    secret = "whsec_" + secrets.token_urlsafe(32)
    ep = WebhookEndpoint(
        organization_id=org_id, direction="out", name=name, url=url, secret_encrypted=crypto.encrypt(secret),
        events=[e for e in dict.fromkeys(selected_events) if e in events.EVENT_TYPES], only_linked=only_linked,
        is_active=True)
    session.add(ep)
    await session.flush()
    audit.record(session, org_id, "webhook.created", "webhook", ep.id, actor, {"name": name, "url": url})
    return ep, secret  # секрет повертається лише тут; у БД він лежить зашифрованим


async def toggle_endpoint(session: AsyncSession, org_id: uuid.UUID, endpoint_id: uuid.UUID, actor: AuditActor) -> None:
    ep = await _get(session, org_id, endpoint_id)
    ep.is_active = not ep.is_active
    audit.record(session, org_id, "webhook.toggled", "webhook", ep.id, actor, {"is_active": ep.is_active})


async def delete_endpoint(session: AsyncSession, org_id: uuid.UUID, endpoint_id: uuid.UUID, actor: AuditActor) -> None:
    ep = await _get(session, org_id, endpoint_id)
    await session.delete(ep)  # доставки видаляються каскадом
    audit.record(session, org_id, "webhook.deleted", "webhook", endpoint_id, actor, {"name": ep.name})


async def list_endpoints(session: AsyncSession, org_id: uuid.UUID) -> list[WebhookEndpoint]:
    return list((await session.execute(select(WebhookEndpoint).where(
        WebhookEndpoint.organization_id == org_id, WebhookEndpoint.direction == "out")
        .order_by(WebhookEndpoint.created_at))).scalars())


async def list_deliveries(session: AsyncSession, org_id: uuid.UUID, limit: int = 50) -> list[dict]:
    rows = (await session.execute(
        select(WebhookDelivery, WebhookEndpoint.name)
        .join(WebhookEndpoint, WebhookEndpoint.id == WebhookDelivery.endpoint_id)
        .where(WebhookDelivery.organization_id == org_id)
        .order_by(WebhookDelivery.created_at.desc()).limit(limit))).all()
    return [{"d": d, "endpoint": name} for d, name in rows]


async def retry_delivery(session: AsyncSession, org_id: uuid.UUID, delivery_id: uuid.UUID, actor: AuditActor) -> None:
    d = (await session.execute(select(WebhookDelivery).where(
        WebhookDelivery.organization_id == org_id, WebhookDelivery.id == delivery_id))).scalar_one_or_none()
    if d is None:
        raise DomainError("not_found", 404)
    if d.status == "failed":
        d.status, d.attempts, d.next_attempt_at, d.last_error = "pending", 0, utcnow(), None
        audit.record(session, org_id, "webhook.delivery_retried", "webhook", d.endpoint_id, actor, {"delivery_id": d.id})


async def send_ping(session: AsyncSession, org_id: uuid.UUID, endpoint_id: uuid.UUID, user_id: uuid.UUID,
                    actor: AuditActor) -> None:
    ep = await _get(session, org_id, endpoint_id)
    u = (await session.execute(select(User.first_name, User.last_name).where(
        User.organization_id == org_id, User.id == user_id))).one()
    title, text = events.render_message(events.PING)
    event_id, now = uuid.uuid4(), utcnow()
    payload = events.build_payload(
        event_id=event_id, event=events.PING, created_at=now, org={"id": str(org_id)},
        recipient={"user_id": str(user_id), "name": f"{u[0]} {u[1]}", "telegram_id": None, "telegram_username": None,
                   "telegram_linked": False},
        title=title, text=text, url="", data={})
    session.add(WebhookDelivery(organization_id=org_id, endpoint_id=ep.id, event=events.PING, event_id=event_id,
                                payload=payload, status="pending", attempts=0, next_attempt_at=now))
    audit.record(session, org_id, "webhook.ping", "webhook", ep.id, actor)
