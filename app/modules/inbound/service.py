import datetime as dt
import hashlib
import json
import logging
import re
import secrets
import uuid

from sqlalchemy import and_, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import DomainError
from app.core.security import sha256_hex
from app.models import (
    Department, DepartmentMembership, InboundEndpoint, InboundEvent, Task, TaskAssignment, User,
)
from app.models.base import utcnow
from app.modules.audit import service as audit
from app.modules.audit.service import AuditActor
from app.modules.inbound import logic
from app.modules.notifications import service as notif
from app.modules.webhooks import crypto

log = logging.getLogger("oms.inbound")
MAX_ENDPOINTS = 10
MAX_ATTEMPTS = 5
RETRY_DELAYS = (30, 120, 600, 1800)  # секунди після невдалої спроби №1..4
VISIBILITY_TIMEOUT = dt.timedelta(minutes=2)
_HEADER_RE = re.compile(r"^[A-Za-z0-9\-]{1,64}$")


async def _get(session: AsyncSession, org_id: uuid.UUID, endpoint_id: uuid.UUID) -> InboundEndpoint:
    ep = (await session.execute(select(InboundEndpoint).where(
        InboundEndpoint.organization_id == org_id, InboundEndpoint.id == endpoint_id))).scalar_one_or_none()
    if ep is None:
        raise DomainError("not_found", 404)
    return ep


def _new_token() -> tuple[str, str, str]:
    token = secrets.token_urlsafe(32)
    return token, sha256_hex(token), token[:6]


async def create_endpoint(session: AsyncSession, org_id: uuid.UUID, name: str, sig_scheme: str, sig_header: str,
                          event_source: str, dedup_source: str, actor: AuditActor):
    name = " ".join((name or "").split())
    if not name or len(name) > 100 or sig_scheme not in ("none", "hmac_sha256"):
        raise DomainError("invalid_input")
    sig_header = (sig_header or "X-Signature").strip()
    if not _HEADER_RE.match(sig_header):
        raise DomainError("invalid_input", 400, "Некоректна назва заголовка підпису")
    try:
        event_source = (event_source or "").strip() or None
        dedup_source = (dedup_source or "").strip() or None
        logic.parse_source(event_source)
        logic.parse_source(dedup_source)
    except ValueError as e:
        raise DomainError("invalid_input", 400, str(e))
    count = (await session.execute(select(func.count()).select_from(InboundEndpoint).where(
        InboundEndpoint.organization_id == org_id))).scalar_one()
    if count >= MAX_ENDPOINTS:
        raise DomainError("too_many_webhooks", 409)
    secret = None
    if sig_scheme == "hmac_sha256":
        secret = "whsec_" + secrets.token_urlsafe(32)
    token, token_hash, prefix = _new_token()
    ep = InboundEndpoint(
        organization_id=org_id, name=name, token_hash=token_hash, token_prefix=prefix,
        secret_encrypted=crypto.encrypt(secret) if secret else None, sig_scheme=sig_scheme, sig_header=sig_header,
        event_source=event_source, dedup_source=dedup_source, rules=[], is_active=True)
    session.add(ep)
    await session.flush()
    audit.record(session, org_id, "inbound.created", "inbound", ep.id, actor, {"name": name, "sig": sig_scheme})
    return ep, token, secret  # токен і секрет показуються один раз: в БД лише хеш токена та зашифрований секрет


async def rotate_token(session: AsyncSession, org_id: uuid.UUID, endpoint_id: uuid.UUID, actor: AuditActor) -> str:
    ep = await _get(session, org_id, endpoint_id)
    token, ep.token_hash, ep.token_prefix = _new_token()
    audit.record(session, org_id, "inbound.rotated", "inbound", ep.id, actor, {"name": ep.name})
    return token


async def toggle_endpoint(session, org_id, endpoint_id, actor: AuditActor) -> None:
    ep = await _get(session, org_id, endpoint_id)
    ep.is_active = not ep.is_active
    audit.record(session, org_id, "inbound.toggled", "inbound", ep.id, actor, {"name": ep.name, "is_active": ep.is_active})


async def delete_endpoint(session, org_id, endpoint_id, actor: AuditActor) -> None:
    ep = await _get(session, org_id, endpoint_id)
    await session.delete(ep)
    audit.record(session, org_id, "inbound.deleted", "inbound", endpoint_id, actor, {"name": ep.name})


async def add_rule(session, org_id, endpoint_id, raw_rule: dict, actor: AuditActor) -> None:
    ep = await _get(session, org_id, endpoint_id)
    try:
        ep.rules = logic.validate_rules([*ep.rules, raw_rule])
    except ValueError as e:
        raise DomainError("invalid_input", 400, str(e))
    audit.record(session, org_id, "inbound.rule_added", "inbound", ep.id, actor, {"name": ep.name, "title": raw_rule.get("title")})


async def remove_rule(session, org_id, endpoint_id, index: int, actor: AuditActor) -> None:
    ep = await _get(session, org_id, endpoint_id)
    if not 0 <= index < len(ep.rules):
        raise DomainError("not_found", 404)
    ep.rules = [r for i, r in enumerate(ep.rules) if i != index]
    audit.record(session, org_id, "inbound.rule_removed", "inbound", ep.id, actor, {"name": ep.name})


async def list_endpoints(session: AsyncSession, org_id: uuid.UUID) -> list[InboundEndpoint]:
    return list((await session.execute(select(InboundEndpoint).where(
        InboundEndpoint.organization_id == org_id).order_by(InboundEndpoint.created_at))).scalars())


async def list_events(session: AsyncSession, org_id: uuid.UUID, limit: int = 50) -> list[dict]:
    rows = (await session.execute(
        select(InboundEvent, InboundEndpoint.name).join(InboundEndpoint, InboundEndpoint.id == InboundEvent.endpoint_id)
        .where(InboundEvent.organization_id == org_id).order_by(InboundEvent.received_at.desc()).limit(limit))).all()
    return [{"e": e, "endpoint": name} for e, name in rows]


async def retry_event(session, org_id, event_id, actor: AuditActor) -> None:
    ev = (await session.execute(select(InboundEvent).where(
        InboundEvent.organization_id == org_id, InboundEvent.id == event_id))).scalar_one_or_none()
    if ev is None:
        raise DomainError("not_found", 404)
    if ev.status == "failed" and ev.signature_ok:
        ev.status, ev.attempts, ev.next_attempt_at, ev.error = "pending", 0, utcnow(), None
        audit.record(session, org_id, "inbound.event_retried", "inbound", ev.endpoint_id, actor, {"event_id": ev.id})


# ---------------- приймання ----------------
async def find_by_token(session: AsyncSession, token: str) -> InboundEndpoint | None:
    return (await session.execute(select(InboundEndpoint).where(
        InboundEndpoint.token_hash == sha256_hex(token), InboundEndpoint.is_active.is_(True)))).scalar_one_or_none()


async def _reject(session: AsyncSession, ep: InboundEndpoint, code: str, status: int, *, signature_ok: bool) -> None:
    """Невдалий запит теж потрапляє в журнал (без тіла), щоб було видно спроби й помилки налаштування."""
    err = DomainError(code, status)
    session.add(InboundEvent(organization_id=ep.organization_id, endpoint_id=ep.id, external_id=f"rejected-{uuid.uuid4()}",
                             signature_ok=signature_ok, status="failed", error=err.message, payload={}, processed_at=utcnow()))
    await session.commit()
    raise err


async def ingest(session: AsyncSession, ep: InboundEndpoint, headers: dict[str, str], body: bytes) -> dict:
    if ep.sig_scheme == "hmac_sha256":
        secret = crypto.decrypt(ep.secret_encrypted or "")
        if not logic.verify_hmac(secret, body, headers.get(ep.sig_header.lower())):
            await _reject(session, ep, "hook_signature_invalid", 401, signature_ok=False)
    try:
        payload = json.loads(body)
        if not isinstance(payload, (dict, list)):
            raise ValueError
    except ValueError:
        await _reject(session, ep, "hook_json_invalid", 400, signature_ok=True)
    event_type = logic.extract(logic.parse_source(ep.event_source), headers, payload)
    external_id = logic.extract(logic.parse_source(ep.dedup_source), headers, payload) or hashlib.sha256(body).hexdigest()
    res = await session.execute(
        pg_insert(InboundEvent).values(
            id=uuid.uuid4(), organization_id=ep.organization_id, endpoint_id=ep.id, external_id=external_id,
            event_type=event_type, signature_ok=True, status="pending", attempts=0, next_attempt_at=utcnow(),
            payload=payload, result=[], received_at=utcnow())
        .on_conflict_do_nothing(constraint="uq_inbound_events_external").returning(InboundEvent.id))
    new_id = res.scalar_one_or_none()
    await session.commit()
    if new_id is None:
        return {"status": "duplicate"}  # повторна доставка тієї ж події: повторно не виконуємо
    return {"status": "accepted", "id": str(new_id)}


# ---------------- обробка (воркер) ----------------
async def claim_events(session_factory, limit: int = 20) -> list[uuid.UUID]:
    async with session_factory() as s:
        now = utcnow()
        rows = list((await s.execute(
            select(InboundEvent).where(InboundEvent.status == "pending", InboundEvent.next_attempt_at <= now)
            .order_by(InboundEvent.next_attempt_at).limit(limit).with_for_update(skip_locked=True))).scalars())
        for ev in rows:
            ev.attempts += 1
            ev.next_attempt_at = now + VISIBILITY_TIMEOUT
        ids = [ev.id for ev in rows]
        await s.commit()
        return ids


async def _active_user_ids(s: AsyncSession, org_id, audience: str) -> set:
    stmt = select(User.id).where(User.organization_id == org_id, User.is_active.is_(True))
    kind, _, ident = audience.partition(":")
    if kind == "user":
        stmt = stmt.where(User.id == uuid.UUID(ident))
    elif kind == "department":
        stmt = stmt.join(DepartmentMembership, and_(DepartmentMembership.organization_id == User.organization_id,
                                                    DepartmentMembership.user_id == User.id)
                         ).where(DepartmentMembership.department_id == uuid.UUID(ident))
    return set((await s.execute(stmt)).scalars())


async def _require_user(s: AsyncSession, org_id, user_id: str | None, what: str):
    if not user_id:
        return None
    uid = uuid.UUID(user_id)
    ok = (await s.execute(select(User.id).where(User.organization_id == org_id, User.id == uid, User.is_active.is_(True)))).first()
    if not ok:
        raise DomainError("member_not_found", 404, f"{what}: учасника не знайдено або його деактивовано")
    return uid


async def _run_action(s: AsyncSession, ep: InboundEndpoint, ev: InboundEvent, index: int, rule: dict, ctx: dict) -> str:
    org = ep.organization_id
    if rule["action"] == "notify":
        recipients = await _active_user_ids(s, org, rule.get("audience", "all"))
        title = logic.render_template(rule["title"], ctx, 120).strip() or "Сповіщення"
        text = logic.render_template(rule["text"], ctx, 1000).strip() or title
        n = await notif.emit(s, org, "announcement", recipients, title=title, text=text, link="/notifications",
                             data={"inbound": ep.name, "event": ev.event_type}, dedup_key=f"hook:{ev.id}:{index}")
        return f"notified:{n}"

    owners = sorted(await notif.owner_ids(s, org), key=str)
    if not owners:
        raise DomainError("unknown", 409, "У організації немає Голови, тож створити завдання нікому")
    title = " ".join(logic.render_template(rule["title"], ctx, 300).split())
    if not title:
        raise DomainError("invalid_input", 400, "Заголовок завдання порожній після підстановки полів")
    assignee = await _require_user(s, org, rule.get("assignee_id"), "Виконавець")
    curator = await _require_user(s, org, rule.get("curator_id"), "Куратор")
    dept = uuid.UUID(rule["department_id"]) if rule.get("department_id") else None
    if dept and not (await s.execute(select(Department.id).where(Department.organization_id == org, Department.id == dept))).first():
        raise DomainError("department_not_found", 404)
    hours = rule.get("deadline_hours")
    task = Task(
        organization_id=org, title=title, description=logic.render_template(rule.get("description", ""), ctx, 10_000) or None,
        status="pending_acceptance" if assignee else "created", priority=rule.get("priority", "normal"),
        deadline=utcnow() + dt.timedelta(hours=hours) if hours is not None else None, author_id=owners[0],
        curator_id=curator, department_id=dept, system_key=f"hook:{ep.id}:{ev.external_id}:{index}"[:160])
    try:
        async with s.begin_nested():
            s.add(task)
            await s.flush()
    except IntegrityError:
        return "already_created"  # повторна обробка тієї ж події: другого завдання немає
    if assignee:
        s.add(TaskAssignment(organization_id=org, task_id=task.id, user_id=assignee, status="pending", assigned_by=owners[0]))
        await s.flush()
        await notif.emit_task_event(s, org, "task.assigned", task, recipients={assignee}, actor_id=None)
    audit.record(s, org, "task.created", "task", task.id, AuditActor(), {"title": title, "via": f"inbound:{ep.name}"})
    return f"task:{task.id}"


async def _finish(session_factory, event_id, *, status: str, error: str | None = None, delay: int | None = None,
                  result: list | None = None) -> None:
    async with session_factory() as s:
        values: dict = {"status": status, "error": (error or None) and error[:300]}
        if result is not None:
            values["result"] = result
        if status in ("processed", "ignored", "failed"):
            values["processed_at"] = utcnow()
        if status == "pending" and delay is not None:
            values["next_attempt_at"] = utcnow() + dt.timedelta(seconds=delay)
        await s.execute(update(InboundEvent).where(InboundEvent.id == event_id).values(**values))
        await s.commit()


async def process_event(session_factory, event_id: uuid.UUID) -> None:
    try:
        async with session_factory() as s:
            ev = (await s.execute(select(InboundEvent).where(InboundEvent.id == event_id))).scalar_one_or_none()
            if ev is None or ev.status != "pending":
                return
            ep = (await s.execute(select(InboundEndpoint).where(InboundEndpoint.id == ev.endpoint_id))).scalar_one_or_none()
            if ep is None or not ep.is_active:
                await _finish(session_factory, event_id, status="failed", error="Вхідний webhook вимкнено або видалено")
                return
            payload = ev.payload
            ctx = {**(payload if isinstance(payload, dict) else {}), "payload": payload, "event": ev.event_type or ""}
            results, errors, matched = [], [], 0
            for i, rule in enumerate(ep.rules):
                if not logic.event_matches(rule["event"], ev.event_type):
                    continue
                matched += 1
                try:
                    async with s.begin_nested():
                        res = await _run_action(s, ep, ev, i, rule, ctx)
                    results.append({"rule": i, "action": rule["action"], "ok": True, "result": res})
                except DomainError as e:  # помилка налаштування правила: повторювати марно
                    results.append({"rule": i, "action": rule["action"], "ok": False, "error": e.message})
                    errors.append(e.message)
            await s.commit()
        if not matched:
            await _finish(session_factory, event_id, status="ignored", result=results)
        elif errors:
            await _finish(session_factory, event_id, status="failed", error=errors[0], result=results)
        else:
            await _finish(session_factory, event_id, status="processed", result=results)
    except Exception as e:  # тимчасова помилка (БД тощо): повтор із затримкою
        log.exception("inbound %s: помилка обробки", event_id)
        async with session_factory() as s:
            attempts = (await s.execute(select(InboundEvent.attempts).where(InboundEvent.id == event_id))).scalar_one_or_none() or 1
        if attempts >= MAX_ATTEMPTS:
            await _finish(session_factory, event_id, status="failed", error=f"{type(e).__name__}: {e}")
        else:
            await _finish(session_factory, event_id, status="pending", delay=RETRY_DELAYS[min(attempts, len(RETRY_DELAYS)) - 1],
                          error=f"{type(e).__name__}: {e}")


async def run_once(session_factory, limit: int = 20) -> int:
    ids = await claim_events(session_factory, limit)
    for event_id in ids:
        await process_event(session_factory, event_id)
    return len(ids)
