"""Кроки нагадувань і ескалації (чисті функції). Кожен крок спрацьовує один раз: нескінченних повторів немає."""
import datetime as dt

# (номер, назва, зсув відносно дедлайну)
STEPS = (
    (1, "r24", dt.timedelta(hours=-24)),
    (2, "r2", dt.timedelta(hours=-2)),
    (3, "overdue", dt.timedelta(0)),
    (4, "overdue_repeat", dt.timedelta(hours=12)),
)
LAST_STEP = STEPS[-1][0]


def due_step(now: dt.datetime, deadline: dt.datetime) -> tuple[int, str] | None:
    """Найпізніший крок, час якого настав. Якщо завдання створене пізно, пропущені кроки не надсилаються."""
    latest = None
    for number, name, offset in STEPS:
        if now >= deadline + offset:
            latest = (number, name)
    return latest
