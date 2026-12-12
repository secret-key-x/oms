import datetime as dt

import pytest

from app.modules.notifications import events
from app.modules.notifications import reminders as rm

D = dt.datetime(2026, 12, 10, 12, 0, tzinfo=dt.timezone.utc)
M = lambda n: dt.timedelta(minutes=n)


def minutes_before(steps):
    return [int((D - s.at).total_seconds() // 60) for s in steps]


def test_thirty_minutes_four_times_gives_two_hours_to_half_hour():
    rules = rm.validate_rules([{"kind": "before", "offset": 30, "count": 4}])
    assert rules == [{"kind": "before", "offset": 30, "count": 4, "every": 30, "to": "auto"}]
    steps = rm.build_schedule(D, rules)
    assert minutes_before(steps) == [120, 90, 60, 30]
    assert [s.name for s in steps] == ["m:120", "m:90", "m:60", "m:30"]


def test_custom_step_and_after_rules_and_dedup_of_same_moment():
    rules = rm.validate_rules([{"kind": "before", "offset": 60, "count": 2, "every": 120},
                               {"kind": "after", "offset": 0, "count": 3, "every": 120},
                               {"kind": "before", "offset": 60, "count": 1}])
    steps = rm.build_schedule(D, rules)
    assert minutes_before(steps) == [180, 60, 0, -120, -240]
    assert [s.after_index for s in steps] == [-1, -1, 0, 1, 2] and [s.overdue for s in steps] == [False, False, True, True, True]
    assert len(steps) == 5  # однаковий момент (за 60 хв) зливається


def test_legacy_rules_reproduce_old_steps_exactly():
    steps = rm.build_schedule(D, rm.LEGACY_RULES)
    assert [s.name for s in steps] == [name for _, name, _ in rm.STEPS]
    assert [s.at for s in steps] == [D + off for _, _, off in rm.STEPS]
    assert [s.after_index for s in steps] == [-1, -1, 0, 1]
    for now, expected in ((D - M(30 * 60), None), (D - M(24 * 60), 0), (D - M(5), 1), (D, 2), (D + M(11 * 60), 2), (D + M(12 * 60), 3), (D + M(99999), 3)):
        old = rm.due_step(now, D)
        assert rm.due_index(now, steps, 0) == expected and (old is None) == (expected is None)


def test_due_index_skips_processed_and_missed_steps():
    steps = rm.build_schedule(D, rm.validate_rules([{"kind": "before", "offset": 30, "count": 4}]))  # -120 -90 -60 -30
    assert rm.due_index(D - M(100), steps, 0) == 0
    assert rm.due_index(D - M(100), steps, 1) is None
    assert rm.due_index(D - M(45), steps, 1) == 2  # -90 пропущено, надсилається найпізніший, що настав
    assert rm.due_index(D, steps, 4) is None and rm.next_at(steps, 4) == rm.NEVER and rm.next_at(steps, 1) == steps[1].at
    assert rm.past_count(steps, D - M(75)) == 2


@pytest.mark.parametrize("bad", [
    "x", [1], [{"kind": "sometimes", "offset": 5}], [{"kind": "before", "offset": 0}], [{"kind": "before", "offset": "a"}],
    [{"kind": "before", "offset": 5, "count": 21}], [{"kind": "before", "offset": 5, "count": 0}], [{"kind": "before", "offset": 5, "every": 0}],
    [{"kind": "before", "offset": 5, "to": "everyone"}], [{"kind": "before", "offset": 60 * 24 * 91}],
    [{"kind": "before", "offset": 60 * 24 * 80, "count": 5, "every": 60 * 24 * 10}],
    [{"kind": "before", "offset": 5}] * 11, [{"kind": "before", "offset": 5, "count": 20}] * 4,
])
def test_validate_rejects(bad):
    with pytest.raises(ValueError):
        rm.validate_rules(bad)


def test_rows_to_rules_units_defaults_and_blank_rows():
    rules = rm.rows_to_rules(["before", "after", "before"], ["1,5", "0", ""], ["h", "m", "m"], ["3", "", ""], ["30", "", ""],
                             ["m", "m", "m"], ["assignees", "auto", "auto"])
    assert rules == [{"kind": "before", "offset": 90, "count": 3, "every": 30, "to": "assignees"},
                     {"kind": "after", "offset": 0, "count": 1, "every": 60, "to": "auto"}]
    assert rm.rows_to_rules([], [], [], [], [], [], []) == []
    for bad in (dict(offsets=["abc"]), dict(offsets=["-5"]), dict(units=["x"])):
        with pytest.raises(ValueError):
            rm.rows_to_rules(["before"], bad.get("offsets", ["5"]), bad.get("units", ["m"]), ["1"], [""], ["m"], ["auto"])


def test_units_roundtrip_and_human_text():
    assert [rm.split_minutes(m) for m in (0, 45, 120, 2880, 90)] == [(0, "m"), (45, "m"), (2, "h"), (2, "d"), (90, "m")]
    assert [rm.human_minutes(m) for m in (30, 90, 180, 1440, 1500)] == ["30 хв", "1 год 30 хв", "3 год", "1 дн.", "1 дн. 1 год"]
    r = rm.validate_rules([{"kind": "before", "offset": 30, "count": 4}])[0]
    assert rm.describe_rule(r) == "за 2 год, 1 год 30 хв, 1 год, 30 хв до дедлайну → за замовчуванням"


def test_recipients():
    a, c = {"a1", "a2"}, "c"
    assert rm.pick_recipients("auto", False, False, a, c) == a and rm.pick_recipients("auto", True, False, a, c) == a | {c}
    assert rm.pick_recipients("auto", False, False, set(), c) == {c}
    assert rm.pick_recipients("assignees", True, False, a, c) == a and rm.pick_recipients("confirmer", False, False, a, c) == {c}
    assert rm.pick_recipients("all", False, False, a, c) == a | {c} and rm.pick_recipients("all", True, True, a, c) == {c}


def test_effective_rules_priority():
    org = {"reminders": {"rules": [{"kind": "before", "offset": 10, "count": 1}]}}
    assert rm.effective_rules([], org) == ([], "task")
    assert rm.effective_rules(None, org)[1] == "org" and rm.effective_rules(None, {})[1] == "default"
    assert rm.effective_rules(None, {"reminders": {"rules": "junk"}})[1] == "default"
    assert rm.effective_rules([{"kind": "x"}], org)[1] == "org"  # зіпсовані власні правила не ламають розсилку
    assert rm.effective_rules(None, {"reminders": {"rules": []}}) == ([], "org")


def test_presets_are_valid_and_form_view_has_blank_rows():
    for key in rm.PRESETS:
        assert rm.preset_rules(key) is None or isinstance(rm.preset_rules(key), list)
    with pytest.raises(ValueError):
        rm.preset_rules("nope")
    v = rm.form_view(rm.LEGACY_RULES, "org")
    assert len(v["rows"]) == len(rm.LEGACY_RULES) + 3 and v["rows"][0]["offset"] == "1" and v["rows"][0]["offset_unit"] == "d"
    assert [k for k, _ in v["presets"]] == ["default", "often", "daily", "off"]


def test_event_texts_for_custom_steps_and_old_ones_unchanged():
    assert "1 год 30 хв" in events.render_message("task.deadline_reminder", title="Т", deadline="x", step="m:90")[1]
    assert "3 год" in events.render_message("task.overdue", title="Т", deadline="x", step="o:180")[1]
    assert "прострочено, дедлайн" in events.render_message("task.overdue", title="Т", deadline="x", step="o:0")[1]
    assert "двох годин" in events.render_message("task.deadline_reminder", title="Т", deadline="x", step="r2")[1]
    assert "доби" in events.render_message("task.deadline_reminder", title="Т", deadline="x", step="r24")[1]
    assert "досі" in events.render_message("task.overdue", title="Т", deadline="x", step="overdue_repeat")[1]
    assert events.render_message("task.deadline_reminder", title="Т", deadline="x")[1]
