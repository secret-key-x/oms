"""Допоміжні функції навігації (чисті, без залежностей)."""
from urllib.parse import parse_qsl, urlsplit

_FLASH = {"msg", "err"}  # одноразові повідомлення, вони не є «станом сторінки»


def _state(query: str) -> list[tuple[str, str]]:
    return sorted((k, v) for k, v in parse_qsl(query, keep_blank_values=True) if k not in _FLASH)


def replace_url(headers, path: str, query: str) -> str | None:
    """Значення для заголовка HX-Replace-Url або None.

    Дія на сторінці (коментар, файл, «прийняти») це POST з редіректом назад на ту саму сторінку. Без цього заголовка HTMX
    додає в історію браузера ще один запис про ту саму сторінку, і кнопка «Назад» кілька разів «нікуди не йде». Тому для boosted-запиту,
    який повертає на ту саму адресу в тому самому стані (без урахування ?msg= та ?err=), запис в історії замінюється.
    Перехід за посиланням на іншу сторінку чи на інші фільтри/сторінку списку це справжній крок: він додається як завжди."""
    if (headers.get("hx-boosted") or "").lower() != "true":
        return None
    try:
        ref = urlsplit(headers.get("referer", ""))
    except ValueError:
        return None
    if ref.path != path or _state(ref.query) != _state(query):
        return None
    if any(c in path + query for c in "\r\n"):
        return None
    return path + ("?" + query if query else "")
