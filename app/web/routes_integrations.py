import uuid

from fastapi import APIRouter, Depends, Form, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.db import get_session
from app.core.errors import DomainError
from app.modules.auth.service import AuthContext
from app.modules.inbound import service as inbound
from app.modules.notifications import events
from app.modules.departments import service as departments
from app.modules.tasks import service as tasks_service
from app.modules.tasks import rules as task_rules
from app.modules.permissions import policy
from app.modules.webhooks import service as webhooks
from app.web.deps import audit_actor, csrf_protect, current, redirect, render

router = APIRouter(dependencies=[Depends(csrf_protect)])


def _require(ctx: AuthContext) -> None:
    if not policy.can_manage_integrations(ctx.actor):
        raise DomainError("forbidden", 403)


async def _page(request: Request, ctx: AuthContext, session: AsyncSession, **extra):
    s = get_settings()
    org = ctx.actor.org_id
    return render(request, "integrations.html", ctx, endpoints=await webhooks.list_endpoints(session, org),
                  deliveries=await webhooks.list_deliveries(session, org), event_labels=events.EVENT_LABELS,
                  secrets_ok=bool(s.secrets_key), allow_private=s.webhook_allow_private, base_url=s.public_base_url,
                  inbound_endpoints=await inbound.list_endpoints(session, org),
                  inbound_events=await inbound.list_events(session, org),
                  people=await tasks_service.assignable_users(session, org, ctx.actor),
                  depts=[r[0] for r in await departments.list_departments(session, org)],
                  priorities=task_rules.PRIORITIES,
                  **{"new_secret": None, "new_inbound": None, "form": {}, "inbound_form": {}, **extra})


@router.get("/integrations")
async def integrations_page(request: Request, ctx: AuthContext = Depends(current),
                            session: AsyncSession = Depends(get_session)):
    _require(ctx)
    return await _page(request, ctx, session)


@router.post("/integrations/webhooks")
async def create_webhook(request: Request, name: str = Form(""), url: str = Form(""), selected: list[str] = Form(default=[], alias="events"),
                         only_linked: str = Form(""), ctx: AuthContext = Depends(current),
                         session: AsyncSession = Depends(get_session)):
    _require(ctx)
    try:
        ep, secret = await webhooks.create_endpoint(session, ctx.actor.org_id, name, url, selected, bool(only_linked),
                                                    audit_actor(ctx))
        await session.commit()
    except DomainError as e:
        await session.rollback()
        return await _page(request, ctx, session, flash_err=e.message, form={"name": name, "url": url})
    resp = await _page(request, ctx, session, flash_msg="Webhook додано. Скопіюйте секрет: він більше не буде показаний.",
                       new_secret=secret)
    resp.headers["Cache-Control"] = "no-store"
    return resp


@router.post("/integrations/webhooks/{endpoint_id}/toggle")
async def toggle(endpoint_id: uuid.UUID, ctx: AuthContext = Depends(current), session: AsyncSession = Depends(get_session)):
    _require(ctx)
    await webhooks.toggle_endpoint(session, ctx.actor.org_id, endpoint_id, audit_actor(ctx))
    await session.commit()
    return redirect("/integrations", msg="webhook_toggled")


@router.post("/integrations/webhooks/{endpoint_id}/delete")
async def delete(endpoint_id: uuid.UUID, ctx: AuthContext = Depends(current), session: AsyncSession = Depends(get_session)):
    _require(ctx)
    await webhooks.delete_endpoint(session, ctx.actor.org_id, endpoint_id, audit_actor(ctx))
    await session.commit()
    return redirect("/integrations", msg="webhook_deleted")


@router.post("/integrations/webhooks/{endpoint_id}/ping")
async def ping(endpoint_id: uuid.UUID, ctx: AuthContext = Depends(current), session: AsyncSession = Depends(get_session)):
    _require(ctx)
    await webhooks.send_ping(session, ctx.actor.org_id, endpoint_id, ctx.actor.user_id, audit_actor(ctx))
    await session.commit()
    return redirect("/integrations", msg="webhook_ping")


@router.post("/integrations/deliveries/{delivery_id}/retry")
async def retry(delivery_id: uuid.UUID, ctx: AuthContext = Depends(current), session: AsyncSession = Depends(get_session)):
    _require(ctx)
    await webhooks.retry_delivery(session, ctx.actor.org_id, delivery_id, audit_actor(ctx))
    await session.commit()
    return redirect("/integrations", msg="delivery_retried")


# ---------- вхідні webhook ----------
def _inbound_url(token: str) -> str:
    return f"{get_settings().public_base_url.rstrip('/')}/hooks/in/{token}"


@router.post("/integrations/inbound")
async def create_inbound(request: Request, name: str = Form(""), sig_scheme: str = Form("none"),
                         sig_header: str = Form("X-Signature"), event_source: str = Form(""), dedup_source: str = Form(""),
                         ctx: AuthContext = Depends(current), session: AsyncSession = Depends(get_session)):
    _require(ctx)
    try:
        ep, token, secret = await inbound.create_endpoint(session, ctx.actor.org_id, name, sig_scheme, sig_header,
                                                          event_source, dedup_source, audit_actor(ctx))
        await session.commit()
    except DomainError as e:
        await session.rollback()
        return await _page(request, ctx, session, flash_err=e.message,
                           inbound_form={"name": name, "sig_header": sig_header, "event_source": event_source,
                                         "dedup_source": dedup_source, "sig_scheme": sig_scheme})
    resp = await _page(request, ctx, session, flash_msg="Вхідний webhook додано. Скопіюйте адресу й секрет: вони більше не будуть показані.",
                       new_inbound={"name": ep.name, "url": _inbound_url(token), "secret": secret})
    resp.headers["Cache-Control"] = "no-store"
    return resp


@router.post("/integrations/inbound/{endpoint_id}/rotate")
async def rotate_inbound(request: Request, endpoint_id: uuid.UUID, ctx: AuthContext = Depends(current),
                         session: AsyncSession = Depends(get_session)):
    _require(ctx)
    token = await inbound.rotate_token(session, ctx.actor.org_id, endpoint_id, audit_actor(ctx))
    await session.commit()
    ep = next(e for e in await inbound.list_endpoints(session, ctx.actor.org_id) if e.id == endpoint_id)
    resp = await _page(request, ctx, session, flash_msg="Адресу змінено. Стара адреса більше не працює.",
                       new_inbound={"name": ep.name, "url": _inbound_url(token), "secret": None})
    resp.headers["Cache-Control"] = "no-store"
    return resp


@router.post("/integrations/inbound/{endpoint_id}/toggle")
async def toggle_inbound(endpoint_id: uuid.UUID, ctx: AuthContext = Depends(current), session: AsyncSession = Depends(get_session)):
    _require(ctx)
    await inbound.toggle_endpoint(session, ctx.actor.org_id, endpoint_id, audit_actor(ctx))
    await session.commit()
    return redirect("/integrations", msg="inbound_toggled")


@router.post("/integrations/inbound/{endpoint_id}/delete")
async def delete_inbound(endpoint_id: uuid.UUID, ctx: AuthContext = Depends(current), session: AsyncSession = Depends(get_session)):
    _require(ctx)
    await inbound.delete_endpoint(session, ctx.actor.org_id, endpoint_id, audit_actor(ctx))
    await session.commit()
    return redirect("/integrations", msg="inbound_deleted")


@router.post("/integrations/inbound/{endpoint_id}/rules")
async def add_inbound_rule(request: Request, endpoint_id: uuid.UUID, event: str = Form("*"), action: str = Form("notify"), title: str = Form(""),
                           description: str = Form(""), text: str = Form(""), priority: str = Form("normal"),
                           deadline_hours: str = Form(""), assignee_id: str = Form(""), department_id: str = Form(""),
                           audience_department: str = Form(""), audience_user: str = Form(""),
                           ctx: AuthContext = Depends(current), session: AsyncSession = Depends(get_session)):
    _require(ctx)
    if action == "create_task":
        raw = {"event": event, "action": action, "title": title, "description": description, "priority": priority,
               "deadline_hours": deadline_hours, "assignee_id": assignee_id, "department_id": department_id}
    else:
        audience = f"user:{audience_user}" if audience_user else (f"department:{audience_department}" if audience_department else "all")
        raw = {"event": event, "action": action, "title": title, "text": text, "audience": audience}
    try:
        await inbound.add_rule(session, ctx.actor.org_id, endpoint_id, raw, audit_actor(ctx))
        await session.commit()
    except DomainError as e:
        await session.rollback()
        if e.status == 404:
            raise
        return await _page(request, ctx, session, status_code=400, flash_err=e.message)  # текст помилки лише з сервера, не з URL
    return redirect("/integrations", msg="inbound_rule_added")


@router.post("/integrations/inbound/{endpoint_id}/rules/{index}/delete")
async def delete_inbound_rule(endpoint_id: uuid.UUID, index: int, ctx: AuthContext = Depends(current),
                              session: AsyncSession = Depends(get_session)):
    _require(ctx)
    await inbound.remove_rule(session, ctx.actor.org_id, endpoint_id, index, audit_actor(ctx))
    await session.commit()
    return redirect("/integrations", msg="inbound_rule_removed")


@router.post("/integrations/inbound-events/{event_id}/retry")
async def retry_inbound_event(event_id: uuid.UUID, ctx: AuthContext = Depends(current), session: AsyncSession = Depends(get_session)):
    _require(ctx)
    await inbound.retry_event(session, ctx.actor.org_id, event_id, audit_actor(ctx))
    await session.commit()
    return redirect("/integrations", msg="inbound_retried")
