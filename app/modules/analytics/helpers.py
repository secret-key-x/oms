"""Чисті допоміжні функції аналітики: тижні, геометрія стовпчиків, безпечний CSV, права."""
import datetime as dt
import uuid

from app.modules.permissions.policy import Actor

PERIODS = (30, 90, 180)


def week_starts(today: dt.date, n: int) -> list[dt.date]:
    """n понеділків, останній це початок поточного тижня."""
    monday = today - dt.timedelta(days=today.weekday())
    return [monday - dt.timedelta(weeks=i) for i in range(n - 1, -1, -1)]


def bar_geometry(a: list[int], b: list[int], width: int = 640, height: int = 160, pad: int = 24) -> list[dict]:
    """Координати парних стовпчиків для inline-SVG (створено / виконано за тиждень)."""
    n = len(a)
    if n == 0:
        return []
    peak = max(max(a, default=0), max(b, default=0), 1)
    plot_h = height - pad
    slot = width / n
    bar_w = max(slot * 0.36, 2)
    out = []
    for i in range(n):
        ha, hb = round(a[i] / peak * plot_h, 1), round(b[i] / peak * plot_h, 1)
        x = round(i * slot + slot * 0.1, 1)
        out.append({"i": i, "x_a": x, "x_b": round(x + bar_w + 2, 1), "w": round(bar_w, 1),
                    "y_a": round(plot_h - ha, 1), "h_a": ha, "y_b": round(plot_h - hb, 1), "h_b": hb,
                    "label_x": round(x + bar_w, 1)})
    return out


def csv_cell(value) -> str:
    """Захист від CSV-ін'єкцій у Excel: клітинки, що починаються з = + - @, отримують апостроф."""
    s = "" if value is None else str(value)
    return "'" + s if s[:1] in ("=", "+", "-", "@", "\t", "\r") else s


def can_view_analytics(a: Actor) -> bool:
    return a.is_owner or a.is_dept_head


def analytics_department(a: Actor, requested: uuid.UUID | None) -> uuid.UUID | None:
    """Голова організації може обрати відділ або дивитись усе, голова відділу бачить лише свій."""
    return requested if a.is_owner else a.department_id


def pct(part: int, total: int) -> int:
    return 0 if total <= 0 else round(part * 100 / total)
