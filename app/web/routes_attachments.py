import uuid

from fastapi import APIRouter, Depends, File, Request, UploadFile
from fastapi.responses import FileResponse
from fastapi.routing import APIRoute

from app.core.config import get_settings
from app.core.db import get_session
from app.core.errors import DomainError
from app.modules.attachments import rules
from app.modules.attachments import service as attachments
from app.modules.auth.service import AuthContext
from app.web.deps import audit_actor, csrf_protect, current, redirect
from sqlalchemy.ext.asyncio import AsyncSession

router = APIRouter()


async def limit_body(request: Request) -> None:
    """Відсікає завеликі запити ще до розбору форми (розбір складає файли у тимчасову пам'ять і на диск).
    На reverse proxy теж задайте client_max_body_size, див. docs/ATTACHMENTS.md."""
    declared = request.headers.get("content-length", "")
    if not declared.isdigit():
        raise DomainError("attachment_length_required", 411)
    if int(declared) > get_settings().attachment_max_bytes * rules.MAX_FILES_PER_REQUEST + 1024 * 1024:
        raise DomainError("attachment_too_large", 413)


class LimitedRoute(APIRoute):
    """Маршрут, що перевіряє розмір запиту ДО розбору тіла. Залежність (Depends) для цього пізня: FastAPI розбирає форму першою."""

    def get_route_handler(self):
        original = super().get_route_handler()

        async def handler(request: Request):
            await limit_body(request)
            return await original(request)

        return handler


upload_router = APIRouter(route_class=LimitedRoute)


@upload_router.post("/tasks/{task_id}/attachments", dependencies=[Depends(csrf_protect)])
async def upload(task_id: uuid.UUID, files: list[UploadFile] = File(...), ctx: AuthContext = Depends(current),
                 session: AsyncSession = Depends(get_session)):
    url = f"/tasks/{task_id}"
    saved: list[str] = []
    store = attachments.get_storage()
    try:
        if len(files) > rules.MAX_FILES_PER_REQUEST:
            raise DomainError("attachment_limit", 400)
        for f in files:
            att = await attachments.add(session, ctx.actor.org_id, ctx.actor, task_id, f.filename or "", f.file, audit_actor(ctx))
            saved.append(att.storage_key)
        await session.commit()
    except BaseException as e:
        await session.rollback()
        for key in saved:  # усе або нічого: файли, збережені в цьому запиті, прибираємо
            store.delete(key)
        if isinstance(e, DomainError) and e.status != 404:
            return redirect(url, err=e.code)
        raise
    return redirect(url, msg="attachment_added")


@router.get("/attachments/{attachment_id}")
async def download(attachment_id: uuid.UUID, ctx: AuthContext = Depends(current), session: AsyncSession = Depends(get_session)):
    att = await attachments.get_for_download(session, ctx.actor.org_id, ctx.actor, attachment_id)
    path = attachments.get_storage().path(att.storage_key)
    if not path.is_file():
        raise DomainError("attachment_not_found", 404)
    ext = rules.extension(att.filename)
    inline = rules.is_inline(ext)
    return FileResponse(path, media_type=rules.content_type(ext), headers={
        "Content-Disposition": rules.content_disposition(att.filename, inline),
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; sandbox",  # навіть підмінений файл у браузері нічого не виконає
        "Cache-Control": "private, no-store",
    })


@router.post("/attachments/{attachment_id}/delete", dependencies=[Depends(csrf_protect)])
async def delete(attachment_id: uuid.UUID, ctx: AuthContext = Depends(current), session: AsyncSession = Depends(get_session)):
    try:
        task_id, key = await attachments.delete(session, ctx.actor.org_id, ctx.actor, attachment_id, audit_actor(ctx))
        await session.commit()
    except DomainError as e:
        await session.rollback()
        if e.status == 404:
            raise
        return redirect("/tasks", err=e.code)
    attachments.get_storage().delete(key)  # файл видаляємо після коміту: відкат не залишить запис без файлу
    return redirect(f"/tasks/{task_id}", msg="attachment_removed")


router.include_router(upload_router)
