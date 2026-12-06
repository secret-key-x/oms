import re
import uuid
from pathlib import Path

from sqlalchemy import func, select, update

from app.core.config import get_settings
from app.models import AuditLog, Task, TaskAttachment
from tests.integration.test_tasks import act, new_task

PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\n%%EOF\n"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


def use_tmp_storage(monkeypatch, tmp_path, **limits):
    s = get_settings()
    monkeypatch.setattr(s, "attachments_dir", str(tmp_path))
    for k, v in limits.items():
        monkeypatch.setattr(s, k, v)
    return tmp_path


def files_on_disk(root: Path) -> list[Path]:
    return [p for p in root.rglob("*") if p.is_file()]


def upload(client, headers, tid, *files):
    return client.post(f"/tasks/{tid}/attachments", files=[("files", f) for f in files], headers=headers)


async def setup(seed):
    org = await seed.org()
    owner, w, outsider = await seed.user(org, role="owner"), await seed.user(org, "В", "Виконавець"), await seed.user(org, "С", "Стороння")
    return org, owner, w, outsider, [await seed.web_headers(u) for u in (owner, w, outsider)]


async def test_upload_list_download_and_delete_flow(client, seed, db, monkeypatch, tmp_path):
    root = use_tmp_storage(monkeypatch, tmp_path)
    org, owner, w, outsider, (ho, hw, hx) = await setup(seed)
    tid = await new_task(client, ho, assignee_ids=[str(w.id)])

    r = await upload(client, hw, tid, ("Звіт 2026.pdf", PDF, "application/pdf"), ("фото.png", PNG, "image/png"))
    assert r.status_code == 303 and "msg=attachment_added" in r.headers["location"]
    rows = (await db.execute(select(TaskAttachment).order_by(TaskAttachment.created_at))).scalars().all()
    assert [a.filename for a in rows] == ["Звіт 2026.pdf", "фото.png"] and rows[0].uploaded_by == w.id
    assert rows[0].size_bytes == len(PDF) and len(rows[0].sha256) == 64
    on_disk = files_on_disk(root)
    assert len(on_disk) == 2 and all(p.name not in ("Звіт 2026.pdf", "фото.png") for p in on_disk)  # на диску лише випадкові ключі

    page = (await client.get(f"/tasks/{tid}", headers=hw)).text
    assert "Файли (2)" in page and "Звіт 2026.pdf" in page and "multipart/form-data" in page
    assert "Файли (2)" in (await client.get(f"/tasks/{tid}", headers=ho)).text

    pdf = await client.get(f"/attachments/{rows[0].id}", headers=hw)
    assert pdf.status_code == 200 and pdf.content == PDF
    assert pdf.headers["content-disposition"].startswith("attachment;") and pdf.headers["content-type"] == "application/octet-stream"
    assert pdf.headers["x-content-type-options"] == "nosniff" and "sandbox" in pdf.headers["content-security-policy"]
    assert "no-store" in pdf.headers["cache-control"]
    img = await client.get(f"/attachments/{rows[1].id}", headers=ho)
    assert img.headers["content-disposition"].startswith("inline;") and img.headers["content-type"] == "image/png"

    assert (await client.get(f"/attachments/{rows[0].id}", headers=hx)).status_code == 404  # сторонній не бачить навіть існування
    assert (await client.get(f"/attachments/{rows[0].id}")).status_code == 303  # без входу
    assert (await client.post(f"/attachments/{rows[0].id}/delete", headers=hx)).status_code == 404

    gone = await client.post(f"/attachments/{rows[0].id}/delete", headers=hw)  # автор файлу видаляє свій
    assert "msg=attachment_removed" in gone.headers["location"] and gone.headers["location"].startswith(f"/tasks/{tid}")
    assert len(files_on_disk(root)) == 1
    await client.post(f"/attachments/{rows[1].id}/delete", headers=ho)  # керівник видаляє чужий
    assert files_on_disk(root) == [] and (await db.execute(select(func.count()).select_from(TaskAttachment))).scalar_one() == 0
    actions = (await db.execute(select(AuditLog.action).where(AuditLog.entity_id == tid))).scalars().all()
    assert actions.count("task.attachment_added") == 2 and actions.count("task.attachment_removed") == 2
    history = (await client.get(f"/tasks/{tid}", headers=ho)).text
    assert "додано файл" in history and "видалено файл" in history


async def test_validation_rejects_bad_files_and_leaves_nothing(client, seed, db, monkeypatch, tmp_path):
    root = use_tmp_storage(monkeypatch, tmp_path, attachment_max_bytes=1000)
    org, owner, w, outsider, (ho, hw, hx) = await setup(seed)
    tid = await new_task(client, ho, assignee_ids=[str(w.id)])
    cases = [(("virus.exe", b"MZ" + b"\x00" * 10, "application/octet-stream"), "attachment_type_not_allowed"),
             (("page.html", b"<html></html>", "text/html"), "attachment_type_not_allowed"),
             (("pic.svg", b"<svg onload=alert(1)/>", "image/svg+xml"), "attachment_type_not_allowed"),
             (("noext", b"data", "application/octet-stream"), "attachment_type_not_allowed"),
             (("fake.pdf", b"<!doctype html><script>alert(1)</script>", "application/pdf"), "attachment_content_mismatch"),
             (("fake.png", PDF, "image/png"), "attachment_content_mismatch"),
             (("empty.txt", b"", "text/plain"), "attachment_empty"),
             (("big.pdf", PDF + b"x" * 2000, "application/pdf"), "attachment_too_large")]
    for f, code in cases:
        r = await upload(client, hw, tid, f)
        assert r.status_code == 303 and f"err={code}" in r.headers["location"], (f[0], r.headers["location"])
    assert files_on_disk(root) == [] and (await db.execute(select(func.count()).select_from(TaskAttachment))).scalar_one() == 0

    mixed = await upload(client, hw, tid, ("ok.pdf", PDF, "application/pdf"), ("bad.exe", b"MZ", "application/octet-stream"))
    assert "err=attachment_type_not_allowed" in mixed.headers["location"]
    assert files_on_disk(root) == [] and (await db.execute(select(func.count()).select_from(TaskAttachment))).scalar_one() == 0  # усе або нічого

    huge = await upload(client, hw, tid, ("huge.pdf", PDF + b"x" * (2 * 1024 * 1024), "application/pdf"))
    assert huge.status_code == 413  # відсікається до розбору форми
    too_many = await upload(client, hw, tid, *[(f"{i}.txt", b"x", "text/plain") for i in range(6)])
    assert "err=attachment_limit" in too_many.headers["location"] and files_on_disk(root) == []


async def test_filename_is_sanitized_and_never_used_as_path(client, seed, db, monkeypatch, tmp_path):
    root = use_tmp_storage(monkeypatch, tmp_path)
    org, owner, w, outsider, (ho, hw, hx) = await setup(seed)
    tid = await new_task(client, ho, assignee_ids=[str(w.id)])
    await upload(client, hw, tid, ("../../etc/passwd.txt", b"root", "text/plain"), ("C:\\x\\y\\<b>z</b>.txt", b"z", "text/plain"))
    names = sorted((await db.execute(select(TaskAttachment.filename))).scalars())
    assert names == ["b_.txt", "passwd.txt"]  # шлях відкинуто, "<", ">" замінено; "</b>" містить слеш, тож лишився хвіст "b>.txt"
    assert not any("/" in n or "\\" in n or ".." in n for n in names)
    assert all(root in p.resolve().parents for p in files_on_disk(root)) and not (tmp_path.parent / "etc").exists()
    page = (await client.get(f"/tasks/{tid}", headers=hw)).text
    assert "<b>z</b>" not in page


async def test_permissions_closed_tasks_and_limits(client, seed, db, monkeypatch, tmp_path):
    root = use_tmp_storage(monkeypatch, tmp_path, attachment_max_per_task=2)
    org = await seed.org()
    owner, w, sub_worker = await seed.user(org, role="owner"), await seed.user(org, "В", "Виконавець"), await seed.user(org, "П", "Підзавдання")
    ho, hw, hs = [await seed.web_headers(u) for u in (owner, w, sub_worker)]
    parent = await new_task(client, ho, assignee_ids=[str(w.id)])
    sub = await new_task(client, ho, parent_task_id=str(parent), title="Підзавдання", assignee_ids=[str(sub_worker.id)])
    assert (await client.get(f"/tasks/{parent}", headers=hs)).status_code == 200  # бачить контекст
    r = await upload(client, hs, parent, ("a.txt", b"a", "text/plain"))
    assert "err=forbidden" in r.headers["location"] and files_on_disk(root) == []  # але не додає до головного
    assert "multipart/form-data" not in (await client.get(f"/tasks/{parent}", headers=hs)).text
    assert "msg=attachment_added" in (await upload(client, hs, sub, ("s.txt", b"s", "text/plain"))).headers["location"]

    await upload(client, hw, parent, ("1.txt", b"1", "text/plain"), ("2.txt", b"2", "text/plain"))
    assert "err=attachment_limit" in (await upload(client, hw, parent, ("3.txt", b"3", "text/plain"))).headers["location"]
    assert len(files_on_disk(root)) == 3
    att = (await db.execute(select(TaskAttachment).where(TaskAttachment.task_id == parent))).scalars().first()
    assert (await client.post(f"/attachments/{att.id}/delete", headers=hs)).headers["location"].find("err=forbidden") > 0  # чужий файл не видалити
    await client.post(f"/attachments/{att.id}/delete", headers=hw)
    await act(client, ho, parent, "cancel", "Скасовано")
    closed = await upload(client, ho, parent, ("late.txt", b"late", "text/plain"))
    assert "err=task_closed" in closed.headers["location"]
    assert "multipart/form-data" not in (await client.get(f"/tasks/{parent}", headers=ho)).text
    left = (await db.execute(select(TaskAttachment).where(TaskAttachment.task_id == parent))).scalars().first()
    assert (await client.get(f"/attachments/{left.id}", headers=hw)).status_code == 200  # завантажувати з закритого завдання можна


async def test_attachments_are_isolated_between_organizations_and_csrf_protected(client, seed, db, monkeypatch, tmp_path):
    use_tmp_storage(monkeypatch, tmp_path)
    a, b = await seed.org("a"), await seed.org("b")
    owner_a, owner_b = await seed.user(a, role="owner"), await seed.user(b, role="owner")
    ha, hb = await seed.web_headers(owner_a), await seed.web_headers(owner_b)
    tid = await new_task(client, ha)
    await upload(client, ha, tid, ("a.pdf", PDF, "application/pdf"))
    att = (await db.execute(select(TaskAttachment))).scalar_one()
    assert (await client.get(f"/attachments/{att.id}", headers=hb)).status_code == 404
    assert (await client.post(f"/attachments/{att.id}/delete", headers=hb)).status_code == 404
    assert (await upload(client, hb, tid, ("b.pdf", PDF, "application/pdf"))).status_code == 404
    no_csrf = await client.post(f"/tasks/{tid}/attachments", files=[("files", ("c.pdf", PDF, "application/pdf"))], headers={"Cookie": ha["Cookie"]})
    assert no_csrf.status_code == 403
    assert (await db.execute(select(func.count()).select_from(TaskAttachment))).scalar_one() == 1


async def test_missing_file_on_disk_gives_404_not_500(client, seed, db, monkeypatch, tmp_path):
    root = use_tmp_storage(monkeypatch, tmp_path)
    org, owner, w, outsider, (ho, hw, hx) = await setup(seed)
    tid = await new_task(client, ho)
    await upload(client, ho, tid, ("a.pdf", PDF, "application/pdf"))
    att = (await db.execute(select(TaskAttachment))).scalar_one()
    for p in files_on_disk(root):
        p.unlink()
    assert (await client.get(f"/attachments/{att.id}", headers=ho)).status_code == 404
