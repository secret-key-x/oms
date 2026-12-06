import datetime as dt
import io
import types
import uuid
from pathlib import Path

import jinja2
import pytest

from app.modules.attachments import rules, storage
from app.modules.permissions import policy as p
from app.modules.permissions.policy import Actor, TaskAccess
from app.web.templating import register


# ---------------- імена ----------------
def test_sanitize_filename_strips_paths_controls_and_windows_chars():
    assert rules.sanitize_filename("../../etc/passwd.txt") == "passwd.txt"
    assert rules.sanitize_filename("C:\\Users\\me\\звіт 2026.pdf") == "звіт 2026.pdf"
    assert rules.sanitize_filename('a<b>:"c|d?.png') == "a_b___c_d_.png"
    assert rules.sanitize_filename("report\u202eexe.pdf") == "report exe.pdf"  # bidi не підміняє розширення
    assert rules.sanitize_filename("  ..  ") == "file" and rules.sanitize_filename(None) == "file" and rules.sanitize_filename("\x00") == "file"
    long = rules.sanitize_filename("я" * 400 + ".pdf")
    assert len(long) == rules.MAX_NAME and long.endswith(".pdf")
    assert rules.extension("A.PDF") == "pdf" and rules.extension("noext") == "" and rules.extension("a.tar.gz") == "gz"


# ---------------- тип і вміст ----------------
def test_allowed_types_exclude_active_content():
    assert {"pdf", "png", "docx", "xlsx", "zip", "txt"} <= rules.ALLOWED
    assert not {"html", "htm", "svg", "js", "exe", "php", "sh", "bat", "xml"} & rules.ALLOWED


def test_sniff_matches_signature_to_extension():
    assert rules.sniff("png", b"\x89PNG\r\n\x1a\n" + b"x") and not rules.sniff("png", b"<html>")
    assert rules.sniff("jpg", b"\xff\xd8\xff\xe0") and rules.sniff("jpeg", b"\xff\xd8\xff\xe1") and not rules.sniff("jpg", b"GIF89a")
    assert rules.sniff("gif", b"GIF89a....") and rules.sniff("gif", b"GIF87a")
    assert rules.sniff("webp", b"RIFF\x00\x00\x00\x00WEBPVP8 ") and not rules.sniff("webp", b"RIFF\x00\x00\x00\x00WAVE")
    assert rules.sniff("pdf", b"%PDF-1.7\n") and rules.sniff("pdf", b"\xef\xbb\xbf%PDF-1.4") and not rules.sniff("pdf", b"<!doctype html>")
    for ext in ("docx", "xlsx", "pptx", "odt", "zip"):
        assert rules.sniff(ext, b"PK\x03\x04rest") and not rules.sniff(ext, b"%PDF")
    assert rules.sniff("zip", b"PK\x05\x06" + b"\x00" * 18)  # порожній архів
    assert rules.sniff("doc", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1") and not rules.sniff("xls", b"PK\x03\x04")
    assert rules.sniff("rtf", b"  {\\rtf1\\ansi") and not rules.sniff("rtf", b"plain")
    assert rules.sniff("txt", "Привіт, світе".encode()) and not rules.sniff("csv", b"a,b\x00\x01")
    assert not rules.sniff("exe", b"MZ")


def test_inline_only_for_images_and_headers_are_safe():
    assert rules.is_inline("png") and rules.is_inline("webp") and not rules.is_inline("pdf") and not rules.is_inline("svg")
    assert rules.content_type("jpg") == "image/jpeg" and rules.content_type("pdf") == "application/octet-stream"
    h = rules.content_disposition('звіт "2026".pdf', inline=False)
    assert h.startswith("attachment;") and "filename*=UTF-8''" in h and '"2026"' not in h and "\n" not in h
    assert "%D0%B7%D0%B2%D1%96%D1%82" in h
    assert rules.content_disposition("a.png", inline=True).startswith("inline;")
    assert 'filename="file"' in rules.content_disposition("звіт", inline=False)


def test_human_size_and_storage_key_have_no_user_input():
    assert rules.human_size(500) == "500 Б" and rules.human_size(2048) == "2 КБ" and rules.human_size(5 * 1024 * 1024) == "5.0 МБ"
    org, att = uuid.uuid4(), uuid.UUID("12345678123456781234567812345678")
    key = rules.storage_key(org, att)
    assert key == f"{org}/12/12345678123456781234567812345678" and ".." not in key


# ---------------- сховище ----------------
def test_storage_saves_hashes_and_cleans_up(tmp_path):
    s = storage.LocalStorage(str(tmp_path))
    size, digest = s.save("o/ab/file1", io.BytesIO(b"hello"), 100)
    assert size == 5 and digest == "2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824"
    assert s.path("o/ab/file1").read_bytes() == b"hello" and not list(tmp_path.rglob("*.part"))
    with pytest.raises(storage.TooLarge):
        s.save("o/ab/big", io.BytesIO(b"x" * 101), 100)
    assert not s.path("o/ab/big").exists() and not list(tmp_path.rglob("*.part")), "завеликий файл не лишає слідів"
    assert s.save("o/ab/exact", io.BytesIO(b"x" * 100), 100)[0] == 100
    s.delete("o/ab/file1")
    assert not s.path("o/ab/file1").exists()
    s.delete("o/ab/does-not-exist")  # видалення неіснуючого не падає


def test_storage_refuses_paths_outside_root(tmp_path):
    s = storage.LocalStorage(str(tmp_path / "root"))
    for bad in ("../outside", "a/../../outside", "/etc/passwd"):
        with pytest.raises(ValueError):
            s.path(bad)
    with pytest.raises(ValueError):
        s.save("../outside", io.BytesIO(b"x"), 10)
    assert not (tmp_path / "outside").exists()
    s.delete("../outside")  # навіть видалення за межі каталогу тихо відхиляється


# ---------------- права ----------------
def actor(role="member", dept=None, uid=None):
    return Actor(user_id=uid or uuid.uuid4(), org_id=uuid.uuid4(), is_owner=role == "owner", department_id=dept, is_dept_head=role == "head")


def test_attach_permission_for_managers_and_assignees_only():
    author, curator, worker, viewer, d1 = (uuid.uuid4() for _ in range(5))
    t = TaskAccess(author_id=author, curator_id=curator, department_id=d1, assignee_ids=frozenset({worker}), child_assignee_ids=frozenset({viewer}))
    assert p.can_attach_to_task(actor("owner"), t) and p.can_attach_to_task(actor(uid=author), t) and p.can_attach_to_task(actor(uid=curator), t)
    assert p.can_attach_to_task(actor("head", d1), t) and p.can_attach_to_task(actor(uid=worker), t)
    assert not p.can_attach_to_task(actor(uid=viewer), t)  # виконавець підзавдання бачить файли головного, але не додає
    assert not p.can_attach_to_task(actor("head", uuid.uuid4()), t) and not p.can_attach_to_task(actor("member", d1), t)


# ---------------- шаблон блоку «Файли» ----------------
env = jinja2.Environment(loader=jinja2.FileSystemLoader(Path(__file__).parent.parent / "app/web/templates"), autoescape=True)
register(env)
NOW = dt.datetime.now(dt.timezone.utc)


def att(**kw):
    a = {"files": [{"id": uuid.uuid4(), "name": "Звіт <b>.pdf</b>", "size_text": "2 КБ", "who": "Лова Голова", "at": NOW, "is_image": False, "can_delete": True},
                   {"id": uuid.uuid4(), "name": "фото.png", "size_text": "1.0 МБ", "who": "А Б", "at": NOW, "is_image": True, "can_delete": False}],
         "can_add": True, "max_text": "10.0 МБ", "limit": 20, "accept": ".pdf,.png"}
    a.update(kw)
    return a


def render_block(**kw):
    ctx = dict(att=att(), d={"task": types.SimpleNamespace(id=uuid.uuid4())}, csrf="tok", tz="Europe/Kyiv")
    ctx.update(kw)
    return env.get_template("_task_attachments.html").render(**ctx)


def test_attachments_block_lists_escapes_and_offers_upload():
    out = render_block()
    assert "Файли (2)" in out and "Звіт &lt;b&gt;.pdf&lt;/b&gt;" in out and "<b>.pdf</b>" not in out
    assert out.count('data-no-progress') >= 2 and 'hx-boost="false"' in out
    assert out.count("/delete") == 1  # кнопка видалення лише там, де можна
    assert out.count('<img class="thumb"') == 1 and 'multipart/form-data' in out and 'accept=".pdf,.png"' in out
    assert 'name="csrf_token"' in out and "До 10.0 МБ" in out and "не більше 20" in out


def test_attachments_block_hidden_or_readonly_when_nothing_to_show():
    assert render_block(att=None).strip() == "" and render_block().count("<section") == 1
    assert render_block(att=att(files=[], can_add=False)).strip() == ""
    view_only = render_block(att=att(can_add=False))
    assert "multipart/form-data" not in view_only and "Файли (2)" in view_only
    assert "Файлів ще немає" in render_block(att=att(files=[]))
