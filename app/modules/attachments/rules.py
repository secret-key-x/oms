"""Чисті правила вкладень: дозволені типи, перевірка вмісту за сигнатурою, безпечні імена, заголовки. Без БД і диска."""
import re
import uuid
from urllib.parse import quote

MAX_FILES_PER_REQUEST = 5
MAX_NAME = 150
IMAGES = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "gif": "image/gif", "webp": "image/webp"}  # без SVG: він виконує скрипти
DOCS = {"pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "odt", "ods", "odp", "rtf", "txt", "csv", "md", "zip"}
ALLOWED = frozenset(IMAGES) | DOCS
_ZIP_BASED = {"docx", "xlsx", "pptx", "odt", "ods", "odp", "zip"}
_OLE = {"doc", "xls", "ppt"}
_TEXT = {"txt", "csv", "md"}
_CTRL = re.compile(r"[\x00-\x1f\x7f\u200b-\u200f\u2028-\u202e\u2066-\u2069]")  # керівні й bidi-символи (підміна розширення)
_BAD = re.compile(r'[<>:"|?*]')


def extension(name: str) -> str:
    return name.rpartition(".")[2].lower() if "." in name else ""


def sanitize_filename(raw: str | None) -> str:
    """Ім'я лише для показу й завантаження: без шляху, керівних символів і знаків, заборонених у Windows."""
    name = (raw or "").replace("\\", "/").split("/")[-1]
    name = _BAD.sub("_", _CTRL.sub(" ", name))
    name = " ".join(name.split()).strip(" .")
    if not name:
        return "file"
    if len(name) > MAX_NAME:
        stem, dot, ext = name.rpartition(".")
        ext = ext[:10] if dot else ""
        name = (stem[: MAX_NAME - len(ext) - 1] + "." + ext) if ext else name[:MAX_NAME]
    return name


def sniff(ext: str, head: bytes) -> bool:
    """Вміст відповідає розширенню (перші байти файлу). Захист від підміни, напр. .pdf, що насправді є сторінкою HTML."""
    if ext == "png":
        return head.startswith(b"\x89PNG\r\n\x1a\n")
    if ext in ("jpg", "jpeg"):
        return head.startswith(b"\xff\xd8\xff")
    if ext == "gif":
        return head[:6] in (b"GIF87a", b"GIF89a")
    if ext == "webp":
        return head[:4] == b"RIFF" and head[8:12] == b"WEBP"
    if ext == "pdf":
        return b"%PDF" in head[:1024]
    if ext in _ZIP_BASED:
        return head.startswith((b"PK\x03\x04", b"PK\x05\x06"))
    if ext in _OLE:
        return head.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1")
    if ext == "rtf":
        return head.lstrip().startswith(b"{\\rtf")
    if ext in _TEXT:
        return b"\x00" not in head
    return False


def is_inline(ext: str) -> bool:
    """Лише зображення показуються в браузері, решта завантажується."""
    return ext in IMAGES


def content_type(ext: str) -> str:
    return IMAGES.get(ext, "application/octet-stream")


def content_disposition(filename: str, inline: bool) -> str:
    ascii_name = re.sub(r"[^A-Za-z0-9._ -]", "_", filename.encode("ascii", "ignore").decode()) or "file"
    return f"{'inline' if inline else 'attachment'}; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename, safe='')}"


def human_size(n: int) -> str:
    if n < 1024:
        return f"{n} Б"
    if n < 1024 * 1024:
        return f"{n / 1024:.0f} КБ"
    return f"{n / 1024 / 1024:.1f} МБ"


def storage_key(org_id: uuid.UUID, attachment_id: uuid.UUID) -> str:
    """Ключ на диску: лише випадкові ідентифікатори, жодного імені від користувача."""
    return f"{org_id}/{attachment_id.hex[:2]}/{attachment_id.hex}"
