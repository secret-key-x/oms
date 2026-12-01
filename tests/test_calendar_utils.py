import datetime as dt

from app.modules.dashboard import calendar_utils as cu

TODAY = dt.date(2026, 11, 26)


def test_parse_month():
    assert cu.parse_month("2026-12", TODAY) == (2026, 12)
    for bad in (None, "", "2026", "2026-13", "2026-00", "abc-de", "1999-05", "2101-01", "2026-1-1"):
        assert cu.parse_month(bad, TODAY) == (2026, 11), bad


def test_shift_month_wraps_years():
    assert cu.shift_month(2026, 12, 1) == (2027, 1)
    assert cu.shift_month(2026, 1, -1) == (2025, 12)
    assert cu.shift_month(2026, 6, 0) == (2026, 6)


def test_month_bounds_use_organization_timezone():
    start, end = cu.month_bounds_utc(2026, 7, "Europe/Kyiv")  # літо: UTC+3
    assert start == dt.datetime(2026, 6, 30, 21, 0, tzinfo=dt.timezone.utc)
    assert end == dt.datetime(2026, 7, 31, 21, 0, tzinfo=dt.timezone.utc)
    start, end = cu.month_bounds_utc(2026, 12, "Europe/Kyiv")  # зима: UTC+2, наступний рік
    assert start == dt.datetime(2026, 11, 30, 22, 0, tzinfo=dt.timezone.utc)
    assert end == dt.datetime(2026, 12, 31, 22, 0, tzinfo=dt.timezone.utc)


def test_deadline_near_midnight_lands_in_local_day():
    late = dt.datetime(2026, 12, 1, 22, 30, tzinfo=dt.timezone.utc)  # у Києві вже 2 грудня
    assert cu.local_date(late, "Europe/Kyiv") == dt.date(2026, 12, 2)


def test_month_weeks_shape():
    weeks = cu.month_weeks(2026, 11)
    assert all(len(w) == 7 for w in weeks)
    assert weeks[0][0].weekday() == 0  # понеділок
    assert dt.date(2026, 11, 1) in weeks[0] and dt.date(2026, 11, 30) in weeks[-1]


def test_leap_day_birthday():
    leap = dt.date(2004, 2, 29)
    assert cu.birthday_key(leap, 2028) == (2, 29)
    assert cu.birthday_key(leap, 2027) == (2, 28)
    assert cu.birthday_key(dt.date(2006, 6, 30), 2027) == (6, 30)


def test_format_day_and_progress():
    assert cu.format_day(dt.date(2026, 11, 26)) == "Чт, 26 листопада"
    assert cu.progress_pct(0, 0) == 0 and cu.progress_pct(1, 3) == 33 and cu.progress_pct(3, 3) == 100
