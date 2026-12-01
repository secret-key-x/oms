import hmac

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.db import get_session
from app.core.errors import DomainError
from app.core.ratelimit import RateLimiter
from app.core.security import InitDataError, new_token, verify_init_data_multi
from app.modules.auth import service as auth
from app.web.deps import COOKIE, current, csrf_protect, redirect, render, set_session_cookie

router = APIRouter()
LOGIN_CSRF_COOKIE = "oms_login_csrf"
_login_limiter = RateLimiter(limit=10, window_seconds=60)  # за IP; для кількох процесів потрібен Redis


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


@router.get("/login")
async def login_page(request: Request):
    token = request.cookies.get(LOGIN_CSRF_COOKIE) or new_token()
    resp = render(request, "login.html", None, login_csrf=token)
    resp.set_cookie(LOGIN_CSRF_COOKIE, token, httponly=True, secure=get_settings().cookie_secure,
                    samesite="lax", max_age=3600, path="/login")
    resp.headers["Cache-Control"] = "no-store"
    return resp


def _check_login_request(request: Request, csrf_field: str) -> None:
    cookie = request.cookies.get(LOGIN_CSRF_COOKIE, "")
    if not cookie or not hmac.compare_digest(cookie, csrf_field):
        raise DomainError("csrf", 403)
    if not _login_limiter.allow(_client_ip(request)):
        raise DomainError("too_many_requests", 429)


async def _finish(session: AsyncSession, token: str) -> RedirectResponse:
    await session.commit()
    resp = redirect("/")
    set_session_cookie(resp, token)
    return resp


@router.post("/login/code")
async def login_code(request: Request, code: str = Form(...), login_csrf: str = Form(""),
                     session: AsyncSession = Depends(get_session)):
    try:
        _check_login_request(request, login_csrf)
        token, _ = await auth.login_with_code(session, code, get_settings().session_ttl_hours)
    except DomainError as e:
        return redirect("/login", err=e.code)
    return await _finish(session, token)


@router.post("/login/password")
async def login_password(request: Request, email: str = Form(...), password: str = Form(...),
                         login_csrf: str = Form(""), session: AsyncSession = Depends(get_session)):
    try:
        _check_login_request(request, login_csrf)
        token, _ = await auth.login_with_password(session, email, password, get_settings().session_ttl_hours)
    except DomainError as e:
        return redirect("/login", err=e.code)
    return await _finish(session, token)


class WebAppAuth(BaseModel):
    init_data: str


@router.post("/auth/telegram-webapp")
async def telegram_webapp_auth(request: Request, body: WebAppAuth, session: AsyncSession = Depends(get_session)):
    """Вхід із Mini App. Підпис initData перевіряється на сервері токеном бота."""
    s = get_settings()
    if not _login_limiter.allow(_client_ip(request)):
        raise DomainError("too_many_requests", 429)
    try:
        data = verify_init_data_multi(body.init_data, s.telegram_bot_token)
    except InitDataError:
        raise DomainError("init_data_invalid", 401)
    token, _ = await auth.login_with_telegram_id(session, data["user"]["id"], s.session_ttl_hours)
    await session.commit()
    resp = JSONResponse({"ok": True})
    set_session_cookie(resp, token)
    return resp


@router.post("/logout", dependencies=[Depends(csrf_protect)])
async def logout(request: Request, session: AsyncSession = Depends(get_session)):
    token = request.cookies.get(COOKIE)
    if token:
        await auth.delete_session(session, token)
        await session.commit()
    resp = RedirectResponse("/login", status_code=303)
    resp.delete_cookie(COOKIE, path="/")
    return resp
