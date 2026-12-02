"""Публічні опитування часу: GET /m/<токен> і POST /m/<токен>/respond. Без входу й без сесійного CSRF:
захист це непередбачуваний токен, ліміт запитів, SameSite=Lax cookie з секретом відповіді та унікальність імен."""
from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.db import get_session
from app.core.errors import DomainError
from app.core.ratelimit import RateLimiter
from app.core.security import InitDataError, verify_init_data_multi
from app.models import Meeting
from app.modules.meetings import service as meetings
from app.web.deps import redirect, render

router = APIRouter()
_limiter = RateLimiter(limit=30, window_seconds=60)  # на IP і опитування; для кількох процесів потрібен Redis
COOKIE_MAX_AGE = 90 * 24 * 3600
TG_MAX_AGE = 24 * 3600  # initData живе довше за вхід: людина може тримати Mini App відкритим


class TgIn(BaseModel):
    init_data: str = Field(max_length=4096)


def _tg_user(init_data: str) -> dict | None:
    """Користувач Telegram з initData, якщо підпис токеном бота дійсний. Інакше None, і діє звичайне введення імені."""
    if not init_data:
        return None
    try:
        return verify_init_data_multi(init_data[:4096], get_settings().telegram_bot_token, TG_MAX_AGE)["user"]
    except InitDataError:
        return None


def _cookie_name(m: Meeting) -> str:
    return "oms_m_" + m.id.hex[:16]


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _page(request: Request, d: dict, **extra):
    extra.setdefault("form_name", d["my_name"])
    resp = render(request, "meeting_public.html", None, d=d, public_page=True, **extra)
    resp.headers["Cache-Control"] = "no-store"
    return resp


@router.get("/m/{token}", include_in_schema=False)
async def public_meeting(token: str, request: Request, session: AsyncSession = Depends(get_session)):
    m = await meetings.public_by_token(session, token)
    return _page(request, await meetings.public_detail(session, m, request.cookies.get(_cookie_name(m))))


@router.post("/m/{token}/respond", include_in_schema=False)
async def public_respond(token: str, request: Request, name: str = Form(""), slots: list[str] = Form(default=[], alias="slot"),
                         tg_init_data: str = Form(""), session: AsyncSession = Depends(get_session)):
    m = await meetings.public_by_token(session, token)
    mid, cname = m.id, _cookie_name(m)
    cookie = request.cookies.get(cname)
    if not _limiter.allow(f"{_client_ip(request)}:{mid}"):
        return redirect(f"/m/{token}", err="too_many_requests")
    try:
        row, secret = await meetings.respond_public(session, m, name, slots, cookie, _tg_user(tg_init_data))
        await session.commit()
        rid = row.id
    except DomainError as e:
        await session.rollback()
        if e.status == 404:
            raise
        m = await meetings.public_by_token(session, token)  # після rollback об'єкти застаріли
        kept = frozenset(int(s) for s in slots if s.isdigit() and len(s) < 6)  # зберігаємо вибір, щоб його не довелося повторювати
        d = await meetings.public_detail(session, m, cookie, override_slots=kept)
        return _page(request, d, status_code=e.status, flash_err=e.message, form_name=name)
    resp = redirect(f"/m/{token}", msg="meeting_saved")
    if secret:
        resp.set_cookie(cname, f"{rid}.{secret}", max_age=COOKIE_MAX_AGE, httponly=True, secure=get_settings().cookie_secure,
                        samesite="lax", path=f"/m/{token}")
    return resp


@router.post("/m/{token}/tg", include_in_schema=False)
async def public_telegram(token: str, request: Request, body: TgIn, session: AsyncSession = Depends(get_session)):
    """Mini App питає: хто я і що я вже відповідав. Відповідь лише після перевірки підпису initData."""
    m = await meetings.public_by_token(session, token)
    if not _limiter.allow(f"{_client_ip(request)}:{m.id}:tg"):
        return JSONResponse({"verified": False}, status_code=429)
    user = _tg_user(body.init_data)
    if user is None:
        return JSONResponse({"verified": False}, headers={"Cache-Control": "no-store"})
    return JSONResponse({"verified": True, **await meetings.tg_lookup(session, m, user)}, headers={"Cache-Control": "no-store"})
