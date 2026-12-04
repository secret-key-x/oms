"""Чисті правила опитувань часу (when2meet): сітка слотів, перевірка вибору, підрахунок, найкращі вікна. Без БД."""
import datetime as dt
import math
import re
from dataclasses import dataclass

from app.modules.dashboard import calendar_utils as cu

MAX_DATES = 31
MIN_STEP = 15  # хвилин
MAX_STEP = 1440  # 24 години: кожен день одним слотом (вибір днів)
MAX_PER_DAY = 96
STEP_CHOICES = (("15", "15 хвилин"), ("30", "30 хвилин"), ("60", "1 година"), ("120", "2 години"), ("180", "3 години"),
                ("240", "4 години"), ("360", "6 годин"), ("720", "12 годин"), ("1440", "Весь день (24 години): вибір днів"))
MAX_SLOTS = 2000  # усього клітинок у сітці
MAX_RESPONSES = 200
MAX_NAME = 60
_CTRL = re.compile(r"[\x00-\x1f\x7f\u200b-\u200f\u2028-\u202e\u2066-\u2069]")  # керівні й bidi-символи (підміна імен)


def expand_range(start: dt.date, end: dt.date, weekdays: set[int]) -> list[dt.date]:
    if end < start:
        raise ValueError("Кінцева дата раніше за початкову")
    if (end - start).days >= 366:
        raise ValueError("Занадто великий діапазон дат")
    days = [start + dt.timedelta(n) for n in range((end - start).days + 1)]
    days = [d for d in days if d.weekday() in weekdays]
    if not days:
        raise ValueError("У діапазоні немає жодного з обраних днів тижня")
    return days


def parse_dates(raw, today: dt.date) -> list[dt.date]:
    """Приймає дати або рядки ISO (також через кому). Повертає відсортований список без дублів."""
    out: set[dt.date] = set()
    for item in raw:
        if isinstance(item, dt.date):
            out.add(item)
            continue
        for part in str(item).replace(";", ",").split(","):
            part = part.strip()
            if not part:
                continue
            try:
                out.add(dt.date.fromisoformat(part))
            except ValueError:
                raise ValueError("Некоректна дата: " + part[:20])
    if not out:
        raise ValueError("Оберіть хоча б одну дату")
    if len(out) > MAX_DATES:
        raise ValueError(f"Забагато дат (максимум {MAX_DATES})")
    days = sorted(out)
    if days[0] < today:
        raise ValueError("Дати не можуть бути в минулому")
    if days[-1] > today + dt.timedelta(days=366):
        raise ValueError("Дати надто далеко в майбутньому")
    return days


def validate_schedule(start_hour: int, end_hour: int, step: int, n_days: int) -> tuple[int, int, int]:
    """Перевіряє години й крок (будь-який від 15 хвилин до 24 годин). Крок 24 години означає «день одним слотом»."""
    if step == MAX_STEP:
        start_hour, end_hour = 0, 24
    if not (0 <= start_hour <= 23 and 1 <= end_hour <= 24 and end_hour > start_hour):
        raise ValueError("Некоректний діапазон годин")
    if not MIN_STEP <= step <= MAX_STEP:
        raise ValueError("Крок має бути від 15 хвилин до 24 годин")
    span = (end_hour - start_hour) * 60
    if span % step:
        raise ValueError("Діапазон годин має ділитися на крок без залишку (наприклад, 9:00–21:00 при кроці 45 хв не вийде)")
    per_day = span // step
    if per_day > MAX_PER_DAY:
        raise ValueError("Забагато проміжків за день: збільште крок")
    if per_day * n_days > MAX_SLOTS:
        raise ValueError(f"Забагато клітинок (максимум {MAX_SLOTS}): зменште кількість днів чи діапазон годин або збільште крок")
    return start_hour * 60, end_hour * 60, step


def window_length(step: int) -> int:
    """Скільки слотів у «найкращому вікні»: приблизно година (для великого кроку один слот)."""
    return max(1, math.ceil(60 / step))


def duration_label(minutes: int) -> str:
    if minutes >= 1440:
        return "весь день"
    return f"{minutes // 60} год" if minutes % 60 == 0 else f"{minutes} хв"


def clock(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


@dataclass(frozen=True)
class Grid:
    """Сітка: стовпці це дати, рядки це проміжки доби. Індекс слота = номер_дня * рядків_за_день + рядок."""

    dates: tuple
    start_minute: int
    end_minute: int
    step: int

    @property
    def per_day(self) -> int:
        return (self.end_minute - self.start_minute) // self.step

    @property
    def total(self) -> int:
        return len(self.dates) * self.per_day

    def row_clock(self, row: int) -> str:
        return clock(self.start_minute + row * self.step)

    @property
    def whole_day(self) -> bool:
        return self.step >= 1440

    def row_label(self, row: int) -> str:
        return "Весь день" if self.whole_day else self.row_clock(row)


def validate_selection(grid: Grid, raw) -> list[int]:
    out: set[int] = set()
    for v in raw:
        try:
            i = int(v)
        except (TypeError, ValueError):
            raise ValueError("slot")
        if not 0 <= i < grid.total:
            raise ValueError("slot")
        out.add(i)
    return sorted(out)


def count_slots(grid: Grid, selections) -> list[int]:
    counts = [0] * grid.total
    for sel in selections:
        for i in sel:
            if 0 <= i < grid.total:
                counts[i] += 1
    return counts


def level(count: int, n: int) -> int:
    """0..4 для кольору теплової карти."""
    return 0 if count <= 0 or n <= 0 else min(4, math.ceil(4 * count / n))


def best_windows(grid: Grid, counts: list[int], length: int, top: int = 5) -> list[dict]:
    """Найкращі вікна з length слотів підряд в межах одного дня: чим більше людей вільні весь проміжок, тим краще."""
    if length < 1 or length > grid.per_day:
        return []
    cands = []
    for d in range(len(grid.dates)):
        base = d * grid.per_day
        for r in range(grid.per_day - length + 1):
            seg = counts[base + r: base + r + length]
            low = min(seg)
            if low > 0:
                cands.append((-low, -sum(seg), base + r))
    cands.sort()
    out, used = [], set()
    for neg_low, _, start in cands:
        span = range(start, start + length)
        if any(i in used for i in span):
            continue
        used.update(span)
        out.append({"start": start, "length": length, "count": -neg_low})
        if len(out) >= top:
            break
    return out


def valid_window(grid: Grid, start: int, length: int) -> bool:
    return (length >= 1 and 0 <= start and start + length <= grid.total
            and start // grid.per_day == (start + length - 1) // grid.per_day)


def describe_window(grid: Grid, start: int, length: int) -> str:
    day, row = divmod(start, grid.per_day)
    if grid.whole_day:
        return cu.format_day(grid.dates[day])
    begin = grid.start_minute + row * grid.step
    return f"{cu.format_day(grid.dates[day])}, {clock(begin)}–{clock(begin + length * grid.step)}"


def clean_name(raw: str | None) -> str:
    name = " ".join(_CTRL.sub(" ", raw or "").split())
    if not name or len(name) > MAX_NAME:
        raise ValueError("name")
    return name


def telegram_name(user: dict) -> str:
    """Повне ім'я з підтверджених даних Telegram (ім'я та прізвище, інакше @username, інакше номер)."""
    parts = [str(user.get("first_name") or ""), str(user.get("last_name") or "")]
    name = " ".join(_CTRL.sub(" ", " ".join(p for p in parts if p)).split())[:MAX_NAME].strip()
    if not name and user.get("username"):
        name = " ".join(_CTRL.sub(" ", "@" + str(user["username"])).split())[:MAX_NAME].strip()
    return name or f"Telegram {user.get('id')}"


def name_key(name: str) -> str:
    return "n:" + name.casefold()
