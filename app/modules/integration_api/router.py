import datetime as dt
import uuid

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.db import get_session
from app.core.errors import DomainError
from app.core.security import sha256_hex
from app.modules.auth import service as auth
from app.modules.integration_api.deps import Principal, require_scope
from app.modules.integration_api.idempotency import run_idempotent
from app.modules.integration_api.schemas import (
    BulkIn, LinkConfirmIn, LoginCodeIn, MemberIn, MemberOut, MemberPatch,
)
from app.modules.members import service as members
from sqlalchemy import select
from app.models import TelegramAccount

router = APIRouter(prefix="/api/integration/v1", tags=["integration"])
IdemHeader = Header(None, alias="Idempotency-Key", max_length=128)


def _out(view: dict) -> dict:
    return jsonable_encoder(MemberOut.from_view(view))


@router.post("/members", status_code=200)
async def upsert_member(
    request: Request, body: MemberIn, idem: str | None = IdemHeader,
    p: Principal = Depends(require_scope("members:write")), session: AsyncSession = Depends(get_session),
):
    """Створює або оновлює учасника. Збіг шукається за telegram_id, потім external_id, потім username."""
    raw = await request.body()

    async def handler():
        user, created = await members.upsert_member(session, p.org_id, body.model_dump(exclude_unset=True), p.audit_actor)
        return (201 if created else 200), _out(await members.get_member_view(session, p.org_id, user.id))

    status, payload = await run_idempotent(session, p, idem, sha256_hex(raw.decode("utf-8", "replace")), handler)
    await session.commit()
    return JSONResponse(payload, status_code=status)


@router.post("/members/bulk")
async def bulk_members(
    request: Request, body: BulkIn, idem: str | None = IdemHeader,
    p: Principal = Depends(require_scope("members:write")), session: AsyncSession = Depends(get_session),
):
    """До 500 записів. Помилка в одному записі не скасовує решту."""
    raw = await request.body()

    async def handler():
        results, counts = [], {"created": 0, "updated": 0, "errors": 0}
        for i, item in enumerate(body.members):
            try:
                data = MemberIn.model_validate(item).model_dump(exclude_unset=True)
            except ValidationError as e:
                counts["errors"] += 1
                results.append({"index": i, "status": "error", "code": "invalid_input",
                                "detail": [f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors()]})
                continue
            try:
                async with session.begin_nested():
                    user, created = await members.upsert_member(session, p.org_id, data, p.audit_actor)
            except DomainError as e:
                counts["errors"] += 1
                results.append({"index": i, "status": "error", "code": e.code, "detail": e.message})
                continue
            except IntegrityError:
                counts["errors"] += 1
                results.append({"index": i, "status": "error", "code": "conflict", "detail": "Конфлікт унікальності."})
                continue
            counts["created" if created else "updated"] += 1
            results.append({"index": i, "status": "created" if created else "updated", "id": str(user.id)})
        return 200, {"summary": counts, "results": results}

    status, payload = await run_idempotent(session, p, idem, sha256_hex(raw.decode("utf-8", "replace")), handler)
    await session.commit()
    return JSONResponse(payload, status_code=status)


@router.get("/members")
async def list_members(
    updated_since: dt.datetime | None = None, include_inactive: bool = False,
    limit: int = Query(100, ge=1, le=200), offset: int = Query(0, ge=0),
    p: Principal = Depends(require_scope("members:read")), session: AsyncSession = Depends(get_session),
):
    views, total = await members.list_members(
        session, p.org_id, updated_since=updated_since, include_inactive=include_inactive,
        limit=limit, offset=offset, order_by_update=True)
    return {"items": [_out(v) for v in views], "total": total, "limit": limit, "offset": offset}


@router.get("/members/{member_id}")
async def get_member(member_id: uuid.UUID, p: Principal = Depends(require_scope("members:read")),
                     session: AsyncSession = Depends(get_session)):
    return _out(await members.get_member_view(session, p.org_id, member_id))


@router.patch("/members/{member_id}")
async def patch_member(member_id: uuid.UUID, body: MemberPatch,
                       p: Principal = Depends(require_scope("members:write")),
                       session: AsyncSession = Depends(get_session)):
    await members.patch_member(session, p.org_id, member_id, body.model_dump(exclude_unset=True), p.audit_actor)
    await session.commit()
    return _out(await members.get_member_view(session, p.org_id, member_id))


@router.delete("/members/{member_id}", status_code=204)
async def deactivate_member(member_id: uuid.UUID, p: Principal = Depends(require_scope("members:write")),
                            session: AsyncSession = Depends(get_session)):
    """М'яке видалення: учасник деактивується, історія його завдань лишається."""
    await members.deactivate_member(session, p.org_id, member_id, p.audit_actor)
    await session.commit()
    return Response(status_code=204)


@router.post("/members/{member_id}/link-code")
async def create_link_code(member_id: uuid.UUID, p: Principal = Depends(require_scope("links:write")),
                           session: AsyncSession = Depends(get_session)):
    """Одноразовий код прив'язки Telegram. Попередній невикористаний код цієї людини анулюється."""
    await members.get_member_view(session, p.org_id, member_id)
    ttl = dt.timedelta(hours=get_settings().link_code_ttl_hours)
    code, expires = await auth.issue_one_time_code(session, p.org_id, member_id, "link", ttl)
    await session.commit()
    return {"member_id": str(member_id), "code": code, "expires_at": expires.isoformat()}


@router.post("/links/confirm")
async def confirm_link(body: LinkConfirmIn, p: Principal = Depends(require_scope("links:write")),
                       session: AsyncSession = Depends(get_session)):
    """Бот передає telegram_id людини і код, який вона ввела. Профіль стає прив'язаним."""
    row = await auth.consume_code(session, "link", body.code, org_id=p.org_id)
    data = {"telegram_id": body.telegram_id}
    if body.telegram_username is not None:
        data["telegram_username"] = body.telegram_username
    await members.patch_member(session, p.org_id, row.user_id, data, p.audit_actor)
    # patch_member позначає джерело integration_api; для підтвердження через код це 'bot'
    acc = (await session.execute(select(TelegramAccount).where(
        TelegramAccount.organization_id == p.org_id, TelegramAccount.user_id == row.user_id))).scalar_one()
    acc.source = "bot"
    await session.commit()
    return _out(await members.get_member_view(session, p.org_id, row.user_id))


@router.post("/login-codes")
async def create_login_code(body: LoginCodeIn, p: Principal = Depends(require_scope("auth:issue")),
                            session: AsyncSession = Depends(get_session)):
    """Бот просить код входу на сайт для людини з уже підтвердженим Telegram."""
    row = (await session.execute(
        select(TelegramAccount.user_id).where(
            TelegramAccount.organization_id == p.org_id, TelegramAccount.telegram_id == body.telegram_id,
            TelegramAccount.status == "confirmed"))).scalar_one_or_none()
    if row is None:
        raise DomainError("member_not_linked", 404)
    view = await members.get_member_view(session, p.org_id, row)
    if not view["is_active"]:
        raise DomainError("member_not_linked", 404)
    ttl = dt.timedelta(minutes=get_settings().login_code_ttl_minutes)
    code, expires = await auth.issue_one_time_code(session, p.org_id, row, "login", ttl)
    await session.commit()
    return {"code": code, "expires_at": expires.isoformat()}
