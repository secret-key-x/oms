"""Чисті функції календаря й прогресу (лише stdlib), тестуються без бази."""
import calendar
import datetime as dt
from zoneinfo import ZoneInfo

MONTHS_UK = ["січень", "лютий", "березень", "квітень", "травень", "червень",
             "липень", "серпень", "вересень", "жовтень", "листопад", "грудень"]
MONTHS_GEN_UK = ["січня", "лютого", "березня", "квітня", "травня", "червня",
                 "липня", "серпня", "вересня", "жовтня", "листопада", "грудня"]
WEEKDAYS_SHORT_UK = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Нд"]


def parse_month(raw: str | None, today: dt.date) -> tuple[int, int]:
    """'2026-12' дає (2026, 12). Некоректне значення дає поточний місяць."""
    try:
        y_s, m_s = (raw or "").split("-")
        y, m = int(y_s), int(m_s)
        if 2000 <= y <= 2100 and 1 <= m <= 12:
            return y, m
    except ValueError:
        pass
    return today.year, today.month


def shift_month(year: int, month: int, delta: int) -> tuple[int, int]:
    idx = year * 12 + (month - 1) + delta
    return idx // 12, idx % 12 + 1


def month_bounds_utc(year: int, month: int, tz_name: str) -> tuple[dt.datetime, dt.datetime]:
    """Початок місяця (включно) і початок наступного (виключно) у UTC, межі за часовим поясом організації."""
    tz = ZoneInfo(tz_name)
    ny, nm = shift_month(year, month, 1)
    start = dt.datetime(year, month, 1, tzinfo=tz).astimezone(dt.timezone.utc)
    end = dt.datetime(ny, nm, 1, tzinfo=tz).astimezone(dt.timezone.utc)
    return start, end


def month_weeks(year: int, month: int) -> list[list[dt.date]]:
    """Тижні місяця, що починаються з понеділка; містять дні сусідніх місяців для заповнення сітки."""
    return calendar.Calendar(firstweekday=0).monthdatescalendar(year, month)


def local_date(value: dt.datetime, tz_name: str) -> dt.date:
    return value.astimezone(ZoneInfo(tz_name)).date()


def birthday_key(birth: dt.date, year: int) -> tuple[int, int]:
    """(місяць, день) святкування у вказаному році. 29 лютого у невисокосний рік святкуємо 28 лютого."""
    if birth.month == 2 and birth.day == 29 and not calendar.isleap(year):
        return 2, 28
    return birth.month, birth.day


def format_day(day: dt.date) -> str:
    return f"{WEEKDAYS_SHORT_UK[day.weekday()]}, {day.day} {MONTHS_GEN_UK[day.month - 1]}"


def progress_pct(done: int, total: int) -> int:
    return 0 if total <= 0 else round(done * 100 / total)
