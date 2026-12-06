"""Вкладення до завдань: додавання, перелік, завантаження, видалення. Права беруться від завдання."""
import asyncio
import uuid

from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import DomainError
from app.models import TaskAttachment, User
from app.modules.attachments import rules, storage
from app.modules.audit import service as audit
from app.modules.audit.service import AuditActor
from app.modules.permissions import policy
from app.modules.permissions.policy import Actor
from app.modules.tasks import rules as task_rules
from app.modules.tasks import service as tasks_service


def get_storage() -> storage.LocalStorage:
    return storage.LocalStorage(get_settings().attachments_dir)


async def _task_snapshot(session: AsyncSession, org_id: uuid.UUID, actor: Actor, task_id: uuid.UUID):
    task = await tasks_service._load_task(session, org_id, task_id)
    snap = await tasks_service._snapshot(session, org_id, task)
    tasks_service._require_view(actor, snap)  # чуже завдання не розкриває навіть свого існування
    return task, snap


async def add(session: AsyncSession, org_id: uuid.UUID, actor: Actor, task_id: uuid.UUID, filename: str, fileobj,
              audit_actor: AuditActor) -> TaskAttachment:
    task, snap = await _task_snapshot(session, org_id, actor, task_id)
    if not policy.can_attach_to_task(actor, snap.access):
        raise DomainError("forbidden", 403)
    if task.status in task_rules.FINAL:
        raise DomainError("task_closed", 409)
    settings = get_settings()
    name = rules.sanitize_filename(filename)
    ext = rules.extension(name)
    if ext not in rules.ALLOWED:
        raise DomainError("attachment_type_not_allowed", 400)
    count = (await session.execute(select(func.count()).select_from(TaskAttachment).where(
        TaskAttachment.organization_id == org_id, TaskAttachment.task_id == task_id))).scalar_one()
    if count >= settings.attachment_max_per_task:
        raise DomainError("attachment_limit", 409)
    head = fileobj.read(8192)
    fileobj.seek(0)
    if not head:
        raise DomainError("attachment_empty", 400)
    if not rules.sniff(ext, head):
        raise DomainError("attachment_content_mismatch", 400)
    att_id = uuid.uuid4()
    key = rules.storage_key(org_id, att_id)
    store = get_storage()
    try:
        size, digest = await asyncio.to_thread(store.save, key, fileobj, settings.attachment_max_bytes)
    except storage.TooLarge:
        raise DomainError("attachment_too_large", 413)
    att = TaskAttachment(id=att_id, organization_id=org_id, task_id=task_id, uploaded_by=actor.user_id, filename=name,
                         content_type=rules.content_type(ext), size_bytes=size, sha256=digest, storage_key=key)
    try:
        session.add(att)
        await session.flush()
        audit.record(session, org_id, "task.attachment_added", "task", task_id, audit_actor, {"note": name, "size": size})
    except BaseException:
        store.delete(key)  # запис у БД не вдався: файл-сирота нікому не потрібен
        raise
    return att


async def get_for_download(session: AsyncSession, org_id: uuid.UUID, actor: Actor, attachment_id: uuid.UUID) -> TaskAttachment:
    att = (await session.execute(select(TaskAttachment).where(
        TaskAttachment.organization_id == org_id, TaskAttachment.id == attachment_id))).scalar_one_or_none()
    if att is None:
        raise DomainError("attachment_not_found", 404)
    await _task_snapshot(session, org_id, actor, att.task_id)  # завантажити може лише той, хто бачить завдання
    return att


async def delete(session: AsyncSession, org_id: uuid.UUID, actor: Actor, attachment_id: uuid.UUID,
                 audit_actor: AuditActor) -> tuple[uuid.UUID, str]:
    """Видаляє запис і повертає (id завдання, ключ файлу). Сам файл видаляє виклик після коміту."""
    att = await get_for_download(session, org_id, actor, attachment_id)
    _, snap = await _task_snapshot(session, org_id, actor, att.task_id)
    if att.uploaded_by != actor.user_id and not policy.can_manage_task(actor, snap.access):
        raise DomainError("forbidden", 403)
    task_id, key, name = att.task_id, att.storage_key, att.filename
    await session.delete(att)
    audit.record(session, org_id, "task.attachment_removed", "task", task_id, audit_actor, {"note": name})
    await session.flush()
    return task_id, key


async def for_detail(session: AsyncSession, org_id: uuid.UUID, actor: Actor, d: dict) -> dict:
    """Дані для блоку «Файли» на сторінці завдання. d це результат tasks.service.get_detail."""
    task = d["task"]
    rows = (await session.execute(
        select(TaskAttachment, User.first_name, User.last_name)
        .join(User, and_(User.organization_id == TaskAttachment.organization_id, User.id == TaskAttachment.uploaded_by))
        .where(TaskAttachment.organization_id == org_id, TaskAttachment.task_id == task.id)
        .order_by(TaskAttachment.created_at))).all()
    manage = d["can_manage"]
    active = {a["user_id"] for a in d["assignees"] if a["status"] != "declined"}
    s = get_settings()
    return {
        "files": [{"id": a.id, "name": a.filename, "size_text": rules.human_size(a.size_bytes), "who": f"{ln} {fn}",
                   "at": a.created_at, "is_image": rules.is_inline(rules.extension(a.filename)),
                   "can_delete": manage or a.uploaded_by == actor.user_id} for a, fn, ln in rows],
        "can_add": (manage or actor.user_id in active) and task.status not in task_rules.FINAL,
        "max_text": rules.human_size(s.attachment_max_bytes), "limit": s.attachment_max_per_task,
        "accept": ",".join("." + e for e in sorted(rules.ALLOWED)),
    }
