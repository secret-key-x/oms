import datetime as dt
import types
import uuid
from pathlib import Path

import jinja2
import pytest

from app.modules.notifications import events, reminders as legacy
from app.modules.notifications import reminder_rules as rm
from app.web.templating import register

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


def test_custom_step_after_rules_and_same_moment_merges():
    rules = rm.validate_rules([{"kind": "before", "offset": 60, "count": 2, "every": 120},
                               {"kind": "after", "offset": 0, "count": 3, "every": 120},
                               {"kind": "before", "offset": 60, "count": 1}])
    steps = rm.build_schedule(D, rules)
    assert minutes_before(steps) == [180, 60, 0, -120, -240] and len(steps) == 5
    assert [s.after_index for s in steps] == [-1, -1, 0, 1, 2]


def test_legacy_rules_reproduce_old_steps_exactly():
    steps = rm.build_schedule(D, rm.LEGACY_RULES)
    assert [s.name for s in steps] == [name for _, name, _ in legacy.STEPS]
    assert [s.at for s in steps] == [D + off for _, _, off in legacy.STEPS]
    for now, expected in ((D - M(30 * 60), None), (D - M(24 * 60), 0), (D - M(5), 1), (D, 2), (D + M(11 * 60), 2), (D + M(12 * 60), 3)):
        assert rm.due_index(now, steps, 0) == expected and (legacy.due_step(now, D) is None) == (expected is None)


def test_due_index_skips_processed_and_missed_steps():
    steps = rm.build_schedule(D, rm.validate_rules([{"kind": "before", "offset": 30, "count": 4}]))
    assert rm.due_index(D - M(100), steps, 0) == 0 and rm.due_index(D - M(100), steps, 1) is None
    assert rm.due_index(D - M(45), steps, 1) == 2
    assert rm.due_index(D, steps, 4) is None and rm.next_at(steps, 4) == rm.NEVER and rm.next_at(steps, 1) == steps[1].at
    assert rm.past_count(steps, D - M(75)) == 2


@pytest.mark.parametrize("bad", [
    "x", [1], [{"kind": "sometimes", "offset": 5}], [{"kind": "before", "offset": 0}], [{"kind": "before", "offset": "a"}],
    [{"kind": "before", "offset": 5, "count": 21}], [{"kind": "before", "offset": 5, "count": 0}], [{"kind": "before", "offset": 5, "every": 0}],
    [{"kind": "before", "offset": 5, "to": "everyone"}], [{"kind": "before", "offset": 60 * 24 * 91}],
    [{"kind": "before", "offset": 60 * 24 * 80, "count": 5, "every": 60 * 24 * 10}],
])
def test_validate_rules_rejects(bad):
    with pytest.raises(ValueError):
        rm.validate_rules(bad)


def test_rows_to_rules_units_defaults_and_blank_rows():
    rules = rm.rows_to_rules(["before", "after", "before"], ["1,5", "0", ""], ["h", "m", "m"], ["3", "", ""], ["30", "", ""],
                             ["m", "m", "m"], ["assignees", "auto", "auto"])
    assert rules == [{"kind": "before", "offset": 90, "count": 3, "every": 30, "to": "assignees"},
                     {"kind": "after", "offset": 0, "count": 1, "every": 60, "to": "auto"}]
    assert rm.rows_to_rules(["before"], [""], ["m"], ["1"], [""], ["m"], ["auto"]) == []
    for offsets, units in ((["abc"], ["m"]), (["-5"], ["m"]), (["5"], ["x"])):
        with pytest.raises(ValueError):
            rm.rows_to_rules(["before"], offsets, units, ["1"], [""], ["m"], ["auto"])


def test_text_helpers_and_recipients():
    assert [rm.human_minutes(m) for m in (30, 90, 180, 1440, 1500)] == ["30 хв", "1 год 30 хв", "3 год", "1 дн.", "1 дн. 1 год"]
    r = rm.validate_rules([{"kind": "before", "offset": 30, "count": 4}])[0]
    assert rm.describe_rule(r) == "за 2 год, 1 год 30 хв, 1 год, 30 хв до дедлайну → за замовчуванням"
    a, c = {"a1", "a2"}, "c"
    assert rm.pick_recipients("auto", False, False, a, c) == a and rm.pick_recipients("auto", True, False, a, c) == a | {c}
    assert rm.pick_recipients("auto", False, False, set(), c) == {c} and rm.pick_recipients("confirmer", False, False, a, c) == {c}
    assert rm.pick_recipients("all", False, False, a, c) == a | {c} and rm.pick_recipients("all", True, True, a, c) == {c}


def test_plates_validation_and_old_flat_format():
    flat = [{"kind": "before", "offset": 10, "count": 1}]
    plates = rm.validate_plates(flat)  # формат попередньої версії
    assert len(plates) == 1 and plates[0]["title"] == "Власні" and plates[0]["rules"][0]["offset"] == 10
    ok = rm.validate_plates([{"title": "  Моє  ", "origin": "weird", "rules": flat}])
    assert ok[0]["title"] == "Моє" and ok[0]["origin"] == "custom"
    assert rm.validate_plates([]) == []
    for bad in ("x", [{"title": "t", "rules": []}], [{"title": "t"}], [{"title": "x" * 61, "rules": flat}],
                [{"title": "t", "rules": flat}] * 9, [{"title": "t", "rules": [{"kind": "before", "offset": 5, "count": 20}] * 4}] * 2):
        with pytest.raises(ValueError):
            rm.validate_plates(bad)
    assert [r["offset"] for r in rm.flatten(rm.validate_plates([{"title": "a", "rules": flat}, {"title": "b", "rules": [{"kind": "before", "offset": 7}]}]))] == [10, 7]


def test_templates_org_config_and_effective_plates():
    rules = [{"kind": "before", "offset": 30, "count": 4}]
    tpl = {"id": "t1", "name": "Інтенсивний", "description": "кожні пів години", "rules": rules}
    settings = {"reminders": {"templates": [tpl], "default": "t1"}}
    templates, default = rm.org_config(settings)
    assert default == "t1" and templates[0]["rules"][0]["every"] == 30
    plates, source = rm.effective_plates(None, settings)
    assert source == "org" and plates[0]["title"] == "Інтенсивний" and plates[0]["origin"] == "template"
    assert rm.effective_plates(None, {})[1] == "default" and rm.effective_plates(None, {})[0][0]["title"] == "Стандартні"
    assert rm.effective_plates(None, {"reminders": {"templates": [tpl], "default": "off"}}) == ([], "org")
    assert rm.org_config({"reminders": {"templates": [tpl], "default": "gone"}})[1] is None  # зниклий шаблон: стандартні
    assert rm.effective_plates([], settings) == ([], "task")  # порожній список означає «без нагадувань» для завдання
    assert rm.effective_plates([{"kind": "x"}], settings)[1] == "org"  # зіпсовані власні дані не ламають розсилку
    old = {"reminders": {"rules": rules}}  # формат попередньої версії
    assert rm.org_config(old)[1] == "org" and rm.effective_plates(None, old)[1] == "org"
    assert rm.org_config({"reminders": {"rules": []}}) == ([], "off")
    for bad in ([{"id": "off", "name": "x", "rules": rules}], [{"id": "a b", "name": "x", "rules": rules}], [{"id": "a", "name": "", "rules": rules}],
                [{"id": "a", "name": "x", "rules": []}], [dict(tpl)] * 2):
        with pytest.raises(ValueError):
            rm.validate_templates(bad)


def test_event_texts_for_custom_steps_and_old_ones_unchanged():
    assert "1 год 30 хв" in events.render_message("task.deadline_reminder", title="Т", deadline="x", step="m:90")[1]
    assert "3 год" in events.render_message("task.overdue", title="Т", deadline="x", step="o:180")[1]
    assert "прострочено, дедлайн" in events.render_message("task.overdue", title="Т", deadline="x", step="o:0")[1]
    assert "двох годин" in events.render_message("task.deadline_reminder", title="Т", deadline="x", step="r2")[1]
    assert "доби" in events.render_message("task.deadline_reminder", title="Т", deadline="x", step="r24")[1]
    assert "досі" in events.render_message("task.overdue", title="Т", deadline="x", step="overdue_repeat")[1]


env = jinja2.Environment(loader=jinja2.FileSystemLoader(Path(__file__).parent.parent / "app/web/templates"), autoescape=True)
register(env)


def test_task_and_settings_partials_render_and_escape():
    rem = {"source": "task", "can_edit": True, "has_deadline": True, "total": 1,
           "plates": [{"title": "Моє <b>x</b>", "origin": "custom", "lines": ["за 30 хв до дедлайну → за замовчуванням"]}],
           "schedule": [{"at": "10.12.2026 11:00", "label": "за 30 хв до дедлайну", "sent": True, "overdue": False}],
           "templates": [{"id": "t1", "name": "Шаблон <i>1</i>", "description": "опис", "lines": ["за 1 год до дедлайну → виконавцям"]}]}
    t = types.SimpleNamespace(id=uuid.uuid4())
    out = env.get_template("_task_reminders.html").render(rem=rem, t=t, csrf="tok")
    assert "Моє &lt;b&gt;x&lt;/b&gt;" in out and "<b>x</b>" not in out and "Шаблон &lt;i&gt;1&lt;/i&gt;" in out
    assert f"/tasks/{t.id}/reminders/add" in out and f"/tasks/{t.id}/reminders/0/delete" in out and "✓" in out and 'name="offset"' in out
    assert "/reminders/add" not in env.get_template("_task_reminders.html").render(rem={**rem, "can_edit": False}, t=t, csrf="tok")
    assert env.get_template("_task_reminders.html").render(t=t, csrf="tok").strip() == ""  # без даних блок не показується
    org = {"default": "t1", "default_label": "Шаблон 1", "can_add": True,
           "templates": [{"id": "t1", "name": "Шаблон <i>1</i>", "description": "опис", "lines": ["правило 1", "правило 2"], "is_default": True}]}
    page = env.get_template("_settings_reminders.html").render(actor=types.SimpleNamespace(is_owner=True), rem_org=org, csrf="tok")
    assert "Шаблон &lt;i&gt;1&lt;/i&gt;" in page and "/settings/reminders/templates/t1/rules/1/delete" in page and "Створити шаблон" in page
    assert env.get_template("_settings_reminders.html").render(actor=types.SimpleNamespace(is_owner=False), rem_org=org, csrf="t").strip() == ""
