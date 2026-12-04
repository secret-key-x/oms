import datetime as dt
import json
import re
import types
import uuid
from pathlib import Path

import jinja2
import pytest

from app.modules.meetings import rules, view
from app.modules.permissions import policy as p
from app.modules.permissions.policy import Actor, MeetingAccess
from app.web.templating import register

TODAY = dt.date(2026, 12, 2)  # середа
D1, D2 = uuid.uuid4(), uuid.uuid4()


def grid(days=2, start=9, end=12, step=60):
    return rules.Grid(tuple(TODAY + dt.timedelta(n) for n in range(days)), start * 60, end * 60, step)


# ---------------- дати ----------------
def test_expand_range_filters_weekdays_and_validates():
    mon_to_sun = rules.expand_range(dt.date(2026, 12, 7), dt.date(2026, 12, 13), {0, 2})
    assert mon_to_sun == [dt.date(2026, 12, 7), dt.date(2026, 12, 9)]
    for start, end, wd in ((dt.date(2026, 12, 5), dt.date(2026, 12, 1), {0}), (dt.date(2026, 12, 7), dt.date(2026, 12, 7), {1}),
                           (dt.date(2026, 1, 1), dt.date(2027, 6, 1), set(range(7)))):
        with pytest.raises(ValueError):
            rules.expand_range(start, end, wd)


def test_parse_dates_accepts_strings_and_dates_and_rejects_bad():
    assert rules.parse_dates(["2026-12-05, 2026-12-03", dt.date(2026, 12, 3)], TODAY) == [dt.date(2026, 12, 3), dt.date(2026, 12, 5)]
    for bad in ([], ["not-a-date"], ["2026-12-01"], ["2030-01-01"], [(TODAY + dt.timedelta(n)).isoformat() for n in range(32)]):
        with pytest.raises(ValueError):
            rules.parse_dates(bad, TODAY)
    assert len(rules.parse_dates([(TODAY + dt.timedelta(n)).isoformat() for n in range(31)], TODAY)) == 31


# ---------------- сітка ----------------
def test_grid_shape_and_clock():
    g = grid(days=3, start=9, end=12, step=30)
    assert (g.per_day, g.total) == (6, 18)
    assert [g.row_clock(r) for r in (0, 1, 5)] == ["09:00", "09:30", "11:30"]
    assert rules.clock(24 * 60) == "24:00"


def test_validate_selection():
    g = grid()
    assert rules.validate_selection(g, ["3", "1", 1]) == [1, 3]
    assert rules.validate_selection(g, []) == []
    for bad in (["6"], ["-1"], ["x"], [None], ["1.5"]):
        with pytest.raises(ValueError):
            rules.validate_selection(g, bad)


def test_counts_levels_and_ignore_out_of_range():
    g = grid()
    assert rules.count_slots(g, [{0, 1}, {1, 99}]) == [1, 2, 0, 0, 0, 0]
    assert [rules.level(c, 4) for c in range(5)] == [0, 1, 2, 3, 4]
    assert rules.level(1, 10) == 1 and rules.level(5, 0) == 0 and rules.level(9, 10) == 4


def test_best_windows_prefers_full_overlap_and_does_not_overlap_itself():
    g = grid(days=2, start=9, end=13, step=60)  # 4 рядки на день, слоти 0-3 і 4-7
    counts = [0, 3, 3, 1, 2, 2, 2, 0]
    ws = rules.best_windows(g, counts, 2)
    assert ws[0] == {"start": 1, "length": 2, "count": 3}
    assert ws[1] == {"start": 4, "length": 2, "count": 2}
    spans = [set(range(w["start"], w["start"] + w["length"])) for w in ws]
    assert all(not (a & b) for i, a in enumerate(spans) for b in spans[i + 1:])
    assert rules.best_windows(g, [0] * 8, 2) == [] and rules.best_windows(g, counts, 5) == []
    cross = rules.best_windows(g, [0, 0, 0, 5, 5, 0, 0, 0], 2)  # вікно не може йти через межу днів
    assert all(w["start"] // 4 == (w["start"] + 1) // 4 for w in cross)


def test_window_validation_and_description():
    g = grid(days=2, start=9, end=13, step=60)
    assert rules.valid_window(g, 1, 2) and not rules.valid_window(g, 3, 2) and not rules.valid_window(g, 7, 2)
    assert not rules.valid_window(g, -1, 1) and not rules.valid_window(g, 0, 0)
    assert rules.describe_window(g, 5, 2) == "Чт, 3 грудня, 10:00–12:00"


def test_clean_name_strips_control_and_bidi_and_limits():
    assert rules.clean_name("  Іван   Петренко ") == "Іван Петренко"
    assert rules.clean_name("A\u202eB\x00C") == "A B C"
    for bad in ("", "   ", "x" * 61, None, "\u200b\u200b"):
        with pytest.raises(ValueError):
            rules.clean_name(bad)
    assert rules.name_key("ІВАН") == rules.name_key("іван")


# ---------------- побудова сторінки ----------------
def test_view_build_levels_windows_and_data():
    g = grid(days=2, start=9, end=12, step=60)
    v = view.build(g, [("А", frozenset({0, 1})), ("Б", frozenset({1}))], frozenset({1}), True)
    assert v["n"] == 2 and v["counts"][:3] == [1, 2, 0]
    assert v["cols"][0]["label"] == "Ср 02.12" and v["rows"][0]["label"] == "09:00" and v["rows"][0]["mark"] is True
    cell = v["rows"][1]["cells"][0]
    assert (cell["i"], cell["count"], cell["level"], cell["mine"]) == (1, 2, 4, True)
    assert v["windows"][0]["text"].startswith("Ср, 2 грудня") and v["windows"][0]["count"] == 2
    data = json.loads(v["data_json"])
    assert data["names"] == ["А", "Б"] and data["slots"] == {"0": [0], "1": [0, 1]}


def test_view_hides_results_when_not_allowed():
    g = grid()
    v = view.build(g, [("Секрет", frozenset({0}))], frozenset({2}), False)
    assert v["n"] == 1 and v["counts"] == [0] * 6 and v["windows"] == [] and "Секрет" not in v["data_json"]
    assert v["rows"][2]["cells"][0]["mine"] is True


def test_safe_json_cannot_close_script_tag():
    out = view.safe_json({"names": ["</script><b>&", "a\u2028b"]})
    assert "<" not in out and ">" not in out and "&" not in out and "\u2028" not in out
    assert json.loads(out)["names"][0] == "</script><b>&"


# ---------------- права ----------------
def actor(role="member", dept=None, uid=None):
    return Actor(user_id=uid or uuid.uuid4(), org_id=uuid.uuid4(), is_owner=role == "owner", department_id=dept, is_dept_head=role == "head")


def test_meeting_permissions():
    author = uuid.uuid4()
    team = MeetingAccess(author, "team", D1)
    org_wide = MeetingAccess(author, "team", None)
    public = MeetingAccess(author, "public", None)
    assert p.can_create_meeting(actor("owner")) and p.can_create_meeting(actor("head", D1)) and not p.can_create_meeting(actor("member", D1))
    assert p.can_manage_meeting(actor("owner"), team) and p.can_manage_meeting(actor(uid=author), team)
    assert p.can_manage_meeting(actor("head", D1), team) and not p.can_manage_meeting(actor("head", D2), team)
    assert not p.can_manage_meeting(actor("head", D1), public)  # публічними керують лише автор і Голова
    assert p.can_respond_meeting(actor("member", D1), team) and not p.can_respond_meeting(actor("member", D2), team)
    assert p.can_respond_meeting(actor("member", None), org_wide) and p.can_respond_meeting(actor("owner"), team)
    assert not p.can_respond_meeting(actor("owner"), public)  # публічні заповнюються лише за посиланням
    assert not p.can_view_meeting(actor("member", D2), team) and not p.can_view_meeting(actor("member", D1), public)


# ---------------- шаблони ----------------
env = jinja2.Environment(loader=jinja2.FileSystemLoader(Path(__file__).parent.parent / "app/web/templates"), autoescape=True)
register(env)
BASE = dict(me=types.SimpleNamespace(first_name="О", last_name="М"), csrf="t", flash_msg=None, flash_err=None, tz="Europe/Kyiv", path="/meetings",
            actor=types.SimpleNamespace(is_owner=True, is_dept_head=False))


def meeting(**kw):
    base = dict(id=uuid.uuid4(), title="Збори <b>команди</b>", description="Опис <i>x</i>", kind="team", status="open", token="tok123",
                timezone="Europe/Kyiv", dates=[TODAY, TODAY + dt.timedelta(1)])
    base.update(kw)
    return types.SimpleNamespace(**base)


def detail(**kw):
    v = view.build(grid(), [("Іван <i>П</i>", frozenset({0, 1})), ("Марія", frozenset({1}))], frozenset({0}), True)
    d = {"meeting": meeting(), "v": v, "can_manage": True, "can_respond": True, "my_answered": True, "public_url": None, "final_text": None,
         "author": "А Б", "audience": "Уся організація", "n": 2}
    d.update(kw)
    return d


def test_detail_page_form_results_and_escaping():
    out = env.get_template("meeting_detail.html").render(**BASE, d=detail())
    assert out.count('type="checkbox" name="slot"') == 6 and out.count("checked") >= 1
    assert "Збори &lt;b&gt;команди&lt;/b&gt;" in out and "<b>команди</b>" not in out
    assert 'id="slot-data"' in out and "Іван &lt;i&gt;П&lt;/i&gt;" in out and "<i>П</i>" not in out
    assert "Обрати цей час" in out and "Видалити опитування" in out and 'data-toggle-day="1"' in out
    assert "</script><b>" not in out.split('id="slot-data"')[1].split("</script>")[0]


def test_detail_hides_controls_for_plain_participant_and_closed():
    d = detail(can_manage=False, can_respond=False, meeting=meeting(status="closed"), final_text="Чт, 3 грудня, 10:00–11:00")
    out = env.get_template("meeting_detail.html").render(**BASE, d=d)
    assert "Керування" not in out and "Зберегти відповідь" not in out and "Обрати цей час" not in out
    assert "Обрано час: Чт, 3 грудня, 10:00–11:00" in out and "відповіді більше не приймаються" in out


def test_detail_shows_public_link_only_to_managers():
    out = env.get_template("meeting_detail.html").render(**BASE, d=detail(meeting=meeting(kind="public"), public_url="https://oms.test/m/tok123"))
    assert "https://oms.test/m/tok123" in out and "Публічне" in out
    assert "https://oms.test/m/" not in env.get_template("meeting_detail.html").render(**BASE, d=detail(public_url=None))


def public_ctx(**kw):
    d = {"meeting": meeting(kind="public"), "v": detail()["v"], "my_name": "Марія", "answered": True, "final_text": None, "n": 2}
    d.update(kw)
    return dict(me=None, csrf="", flash_msg=None, flash_err=None, tz="Europe/Kyiv", path="/m/tok123", public_page=True,
                form_name="Марія", d=d)


def test_public_page_has_no_login_and_escapes_name_field():
    out = env.get_template("meeting_public.html").render(**{**public_ctx(), "form_name": '"><script>x</script>'})
    assert 'action="/m/tok123/respond"' in out and 'name="name"' in out and "<script>x</script>" not in out
    assert "Ви вже відповіли як «Марія»" in out and "csrf_token" not in out


def test_public_page_closed_and_hidden_results():
    hidden = view.build(grid(), [("Секрет", frozenset({0}))], frozenset(), False)
    out = env.get_template("meeting_public.html").render(**public_ctx(v=hidden, meeting=meeting(kind="public", status="closed")))
    assert "Зберегти відповідь" not in out and "Секрет" not in out and "не показує загальний результат" in out


def test_new_form_and_list_pages():
    form = env.get_template("meeting_new.html").render(**BASE, form={}, depts=[types.SimpleNamespace(id=uuid.uuid4(), name="Медіа")],
                                                        today_iso="2026-12-02", weekdays=["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Нд"], steps=rules.STEP_CHOICES)
    assert 'name="date_from"' in form and form.count('name="weekdays"') == 7 and "Відділ: Медіа" in form and 'value="public"' in form
    assert 'name="step_custom"' in form and 'name="all_day"' in form and 'value="custom"' in form
    assert 'value="1440"' in form and "Весь день (24 години)" in form and 'value="15"' in form
    rows = [{"meeting": meeting(), "n": 3, "can_manage": True, "range": "02.12.2026 – 03.12.2026"}]
    page = env.get_template("meetings.html").render(**BASE, rows=rows, can_create=True)
    assert "Збори &lt;b&gt;команди&lt;/b&gt;" in page and "відповіли: 3" in page and "Нове опитування" in page
    assert "Опитувань поки що немає" in env.get_template("meetings.html").render(**BASE, rows=[], can_create=False)


def test_static_assets_exist_and_cookie_free_js():
    root = Path(__file__).parent.parent / "app/web/static"
    js = (root / "meetings.js").read_text()
    assert "pointerdown" in js and "innerHTML" not in js  # імена показуються через textContent
    assert "touchstart" in js and "touchmove" in js and "passive: false" in js  # пальцем можна вести по клітинках
    assert re.search(r"\.mgrid\s*\{", (root / "app.css").read_text())


# ---------------- ім'я з Telegram ----------------
def test_telegram_name_full_name_fallbacks_and_cleaning():
    assert rules.telegram_name({"id": 1, "first_name": "Іван", "last_name": "Петренко"}) == "Іван Петренко"
    assert rules.telegram_name({"id": 1, "first_name": "Іван"}) == "Іван"
    assert rules.telegram_name({"id": 1, "first_name": "", "username": "ivan_p"}) == "@ivan_p"
    assert rules.telegram_name({"id": 7}) == "Telegram 7"
    assert rules.telegram_name({"id": 1, "first_name": "A\u202eB", "last_name": "C\x00D"}) == "A B C D"
    assert len(rules.telegram_name({"id": 1, "first_name": "я" * 100})) == rules.MAX_NAME


def test_public_form_has_telegram_hooks():
    out = env.get_template("meeting_public.html").render(**public_ctx())
    assert "data-public-form" in out and 'data-tg-url="/m/tok123/tg"' in out and 'name="tg_init_data"' in out
    assert 'id="tg-note"' in out and "hidden" in out.split('id="tg-note"')[1][:40]


# ---------------- свій крок і «день одним слотом» ----------------
def test_validate_schedule_custom_steps_and_limits():
    assert rules.validate_schedule(9, 21, 60, 3) == (540, 1260, 60)
    assert rules.validate_schedule(9, 18, 45, 3) == (540, 1080, 45)  # свій крок, що ділить діапазон
    assert rules.validate_schedule(0, 24, 15, 20) == (0, 1440, 15)
    assert rules.validate_schedule(5, 6, 1440, 3) == (0, 1440, 1440)  # 24 години: день одним слотом, години ігноруються
    for args in ((9, 12, 50, 1), (9, 12, 10, 1), (9, 12, 1500, 1), (9, 9, 60, 1), (9, 25, 60, 1), (0, 24, 15, 21), (-1, 5, 60, 1)):
        with pytest.raises(ValueError):
            rules.validate_schedule(*args)


def test_whole_day_grid_labels_windows_and_view():
    g = rules.Grid(tuple(TODAY + dt.timedelta(n) for n in range(3)), 0, 1440, 1440)
    assert (g.per_day, g.total, g.whole_day) == (1, 3, True)
    assert g.row_label(0) == "Весь день" and rules.describe_window(g, 1, 1) == "Чт, 3 грудня"
    assert [rules.window_length(s) for s in (15, 30, 45, 60, 120, 1440)] == [4, 2, 2, 1, 1, 1]
    assert [rules.duration_label(m) for m in (60, 120, 90, 1440)] == ["1 год", "2 год", "90 хв", "весь день"]
    v = view.build(g, [("А", frozenset({0, 1})), ("Б", frozenset({1}))], frozenset({0}), True)
    assert v["whole_day"] is True and v["window_label"] == "весь день" and v["rows"][0]["label"] == "Весь день"
    assert v["rows"][0]["cells"][1]["label"] == "Чт 03.12" and v["windows"][0]["text"] == "Чт, 3 грудня"
    assert rules.valid_window(g, 2, 1) and not rules.valid_window(g, 2, 2)


def test_pages_for_whole_day_and_draw_toggle():
    g = rules.Grid((TODAY, TODAY + dt.timedelta(1)), 0, 1440, 1440)
    v = view.build(g, [("Іван", frozenset({0}))], frozenset(), True)
    out = env.get_template("meeting_detail.html").render(**BASE, d=detail(v=v))
    assert "data-draw-toggle" in out and "Проведіть по днях" in out and "вікно: весь день" in out and out.count('name="slot"') == 2
    hourly = env.get_template("meeting_detail.html").render(**BASE, d=detail())
    assert "Проведіть по клітинках" in hourly and "вікно: 1 год" in hourly
