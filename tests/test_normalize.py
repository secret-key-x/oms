import datetime as dt

import pytest

from app.core.normalize import normalize_username, parse_date


@pytest.mark.parametrize("raw,expected", [
    ("@Gordiy_1030", "gordiy_1030"), ("gordiy_1030", "gordiy_1030"), ("  @Name_1 ", "name_1"),
    ("https://t.me/Some_Name", "some_name"), ("t.me/Some_Name", "some_name"),
    ("", None), ("   ", None), ("@", None), (None, None),
])
def test_username_ok(raw, expected):
    assert normalize_username(raw) == expected


@pytest.mark.parametrize("raw", ["ab", "1abcde", "has space", "кирилиця", "a" * 33, "bad-dash"])
def test_username_invalid(raw):
    with pytest.raises(ValueError):
        normalize_username(raw)


@pytest.mark.parametrize("raw", ["30.06.2006", "2006-06-30", "30/06/2006", "30-06-2006", dt.date(2006, 6, 30),
                                 dt.datetime(2006, 6, 30, 12, 0)])
def test_date_formats(raw):
    assert parse_date(raw) == dt.date(2006, 6, 30)


def test_date_empty_is_none():
    assert parse_date(None) is None and parse_date("") is None


@pytest.mark.parametrize("raw", ["31.02.2006", "not a date", "1850-01-01", "2999-01-01"])
def test_date_invalid(raw):
    with pytest.raises(ValueError):
        parse_date(raw)
