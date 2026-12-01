import hmac
import uuid
from pathlib import Path
from urllib.parse import quote

from fastapi import Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.db import get_session
from app.core.errors import DomainError
from app.core.i18n import ERRORS, MESSAGES
from app.modules.auth import service as auth
from app.modules.audit.service import AuditActor
from app.web.templating import register as register_templating

COOKIE = "oms_session"
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))  # автоекранування HTML увімкнене за замовчуванням


register_templating(templates.env)


class NeedLogin(Exception):
    pass


async def current(request: Request, session: AsyncSession = Depends(get_session)) -> auth.AuthContext:
    token = request.cookies.get(COOKIE)
    ctx = await auth.get_context(session, token) if token else None
    if ctx is None:
        raise NeedLogin()
    return ctx


async def csrf_protect(request: Request, ctx: auth.AuthContext = Depends(current)) -> None:
    if request.method in SAFE_METHODS:
        return
    token = request.headers.get("x-csrf-token")
    if not token:
        form = await request.form()
        token = form.get("csrf_token")
    if not token or not hmac.compare_digest(str(token), ctx.csrf_token):
        raise HTTPException(status_code=403, detail=ERRORS["csrf"])


def audit_actor(ctx: auth.AuthContext) -> AuditActor:
    return AuditActor(user_id=ctx.actor.user_id)


def render(request: Request, name: str, ctx: auth.AuthContext | None, status_code: int = 200, **extra):
    """Спільний контекст: поточний користувач, CSRF-токен і підтвердження/помилка з ?msg= та ?err=."""
    data = {
        "me": ctx.user if ctx else None,
        "actor": ctx.actor if ctx else None,
        "csrf": ctx.csrf_token if ctx else "",
        "flash_msg": MESSAGES.get(request.query_params.get("msg", "")),
        "flash_err": ERRORS.get(request.query_params.get("err", "")),
        "path": request.url.path,
        "tz": ctx.tz if ctx else "Europe/Kyiv",
        "unread": ctx.unread if ctx else 0,
    }
    data.update(extra)
    resp = templates.TemplateResponse(request, name, data, status_code=status_code)
    return resp


def redirect(url: str, msg: str | None = None, err: str | None = None) -> RedirectResponse:
    if msg:
        url += ("&" if "?" in url else "?") + "msg=" + quote(msg)
    if err:
        url += ("&" if "?" in url else "?") + "err=" + quote(err)
    return RedirectResponse(url, status_code=303)


def set_session_cookie(resp, token: str) -> None:
    s = get_settings()
    resp.set_cookie(COOKIE, token, max_age=s.session_ttl_hours * 3600, httponly=True,
                    secure=s.cookie_secure, samesite="lax", path="/")


def parse_uuid(value: str | None) -> uuid.UUID | None:
    if not value:
        return None
    try:
        return uuid.UUID(value)
    except ValueError:
        raise DomainError("invalid_input")
