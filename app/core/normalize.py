import datetime as dt
import re

_USERNAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{4,31}$")
_DATE_FORMATS = ("%Y-%m-%d", "%d.%m.%Y", "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%y")


def normalize_username(value: str | None) -> str | None:
    """'@Name', 'https://t.me/name' і 'name' дають 'name'. Порожнє значення дає None."""
    if value is None:
        return None
    s = value.strip()
    for prefix in ("https://t.me/", "http://t.me/", "t.me/"):
        if s.lower().startswith(prefix):
            s = s[len(prefix):]
    s = s.lstrip("@").strip()
    if not s:
        return None
    if not _USERNAME_RE.match(s):
        raise ValueError("Некоректний Telegram username")
    return s.lower()


def parse_date(value) -> dt.date | None:
    if value is None or value == "":
        return None
    if isinstance(value, dt.datetime):
        d = value.date()
    elif isinstance(value, dt.date):
        d = value
    else:
        s = str(value).strip()
        d = None
        for fmt in _DATE_FORMATS:
            try:
                d = dt.datetime.strptime(s, fmt).date()
                break
            except ValueError:
                continue
        if d is None:
            raise ValueError("Некоректна дата. Формати: РРРР-ММ-ДД або ДД.ММ.РРРР")
    if d.year < 1900 or d > dt.date.today():
        raise ValueError("Дата народження поза допустимим діапазоном")
    return d
