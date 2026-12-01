"""Публічний приймач вхідних webhook: POST /hooks/in/<токен>. Без сесії та CSRF: захист це токен, підпис і ліміти."""
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.db import get_session
from app.core.errors import DomainError
from app.core.ratelimit import RateLimiter
from app.modules.inbound import service as inbound

router = APIRouter()
_limiter = RateLimiter(limit=120, window_seconds=60)  # на endpoint; для кількох процесів потрібен Redis


def _err(code: str, status: int, message: str | None = None) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message or DomainError(code).message}}, status_code=status)


@router.post("/hooks/in/{token}", include_in_schema=False)
async def receive(token: str, request: Request, session: AsyncSession = Depends(get_session)):
    ep = await inbound.find_by_token(session, token)
    if ep is None:
        return _err("not_found", 404, "Не знайдено")  # однакова відповідь для невідомого й вимкненого токена
    if not _limiter.allow(str(ep.id)):
        return _err("too_many_requests", 429)
    limit = get_settings().inbound_max_body_bytes
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > limit:
        return _err("hook_too_large", 413)
    chunks, size = [], 0
    async for chunk in request.stream():  # читаємо потоком, щоб величезне тіло не заповнило пам'ять
        size += len(chunk)
        if size > limit:
            return _err("hook_too_large", 413)
        chunks.append(chunk)
    ctype = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if ctype and ctype != "application/json" and not ctype.endswith("+json"):
        return _err("hook_media_type", 415)
    headers = {k.lower(): v for k, v in request.headers.items()}
    try:
        result = await inbound.ingest(session, ep, headers, b"".join(chunks))
    except DomainError as e:
        return _err(e.code, e.status, e.message)
    return JSONResponse(result, status_code=200 if result["status"] == "duplicate" else 202)
