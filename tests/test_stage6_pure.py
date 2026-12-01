import datetime as dt
import glob
import hashlib
import hmac
import re
import uuid
from pathlib import Path

import pytest

from app.modules.analytics import helpers as ah
from app.modules.audit import labels
from app.modules.inbound import logic as il
from app.modules.permissions.policy import Actor
from app.modules.push import vapid
from app.modules.tasks import rules

ORG, D1, D2 = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()


# ---------------- вхідні webhook ----------------
def test_get_path_dicts_lists_and_missing():
    data = {"a": {"b": [{"c": 1}, {"c": 2}]}, "x": None}
    assert il.get_path(data, "a.b.1.c") == 2
    assert il.get_path(data, "a.b.5.c") is None and il.get_path(data, "a.z") is None
    assert il.get_path(data, "x.y") is None and il.get_path([1, 2], "1") == 2


def test_parse_source_and_extract():
    assert il.parse_source("header:X-GitHub-Event") == ("header", "x-github-event")
    assert il.parse_source("json:repository.name") == ("json", "repository.name")
    assert il.parse_source("  ") is None and il.parse_source(None) is None
    for bad in ("body:x", "header:", "json:a b", "header:x;y", "x"):
        with pytest.raises(ValueError):
            il.parse_source(bad)
    headers, payload = {"x-github-event": "push"}, {"type": "alert", "obj": {"k": 1}, "n": 5}
    assert il.extract(("header", "x-github-event"), headers, payload) == "push"
    assert il.extract(("json", "type"), headers, payload) == "alert"
    assert il.extract(("json", "n"), headers, payload) == "5"
    assert il.extract(("json", "obj"), headers, payload) is None  # складені значення не беремо
    assert il.extract(None, headers, payload) is None and il.extract(("json", "zzz"), headers, payload) is None


def test_render_template_is_read_only():
    ctx = {"event": "alert", "repo": {"name": "oms"}, "list": [1, 2], "n": 3}
    assert il.render_template("Збірка {{ repo.name }} ({{event}}) №{{ n }}", ctx) == "Збірка oms (alert) №3"
    assert il.render_template("{{ missing }}|{{ repo.zzz }}", ctx) == "|"
    assert il.render_template("{{ list }}", ctx) == "[1, 2]"
    # нічого не виконується і службові поля недосяжні
    assert il.render_template("{{ __class__ }}{{ repo.__class__ }}{{ 7*7 }}", ctx) == "{{ 7*7 }}"
    assert il.render_template("a\x00b\x07c", {}) == "abc"
    assert len(il.render_template("x" * 5000, {}, limit=100)) == 100


def test_verify_hmac_formats():
    body = '{"a":1}'.encode()
    hexsig = hmac.new(b"s3cret", body, hashlib.sha256).hexdigest()
    assert il.verify_hmac("s3cret", body, hexsig)
    assert il.verify_hmac("s3cret", body, "sha256=" + hexsig)
    assert il.verify_hmac("s3cret", body, "SHA256=" + hexsig.upper())
    assert not il.verify_hmac("s3cret", body + b" ", hexsig)
    assert not il.verify_hmac("other", body, hexsig)
    for bad in (None, "", "sha256=", "zzz"):
        assert not il.verify_hmac("s3cret", body, bad)


def test_event_matching():
    assert il.event_matches("push", "push") and not il.event_matches("push", "pull")
    assert il.event_matches("*", "anything") and il.event_matches("*", None)
    assert il.event_matches("alert.*", "alert.fired") and not il.event_matches("alert.*", "alerts")
    assert not il.event_matches("push", None)


def valid_task_rule(**kw):
    r = {"event": "alert.*", "action": "create_task", "title": "Збій {{ service }}", "priority": "high", "deadline_hours": "24",
         "assignee_id": str(uuid.uuid4())}
    r.update(kw)
    return r


def test_validate_rules_ok_and_normalized():
    out = il.validate_rules([valid_task_rule(), {"event": "*", "action": "notify", "title": "Т", "text": "Х", "audience": "all"}])
    assert out[0]["deadline_hours"] == 24 and out[0]["priority"] == "high" and out[0]["curator_id"] is None
    assert out[1]["audience"] == "all"
    dept = str(uuid.uuid4())
    assert il.validate_rule({"action": "notify", "title": "Т", "text": "Х", "audience": f"department:{dept}"})["audience"] == f"department:{dept}"
    assert il.validate_rule(valid_task_rule(event=""))["event"] == "*"
    assert il.validate_rule(valid_task_rule(deadline_hours=""))["deadline_hours"] is None


@pytest.mark.parametrize("bad", [
    {"action": "run_shell", "title": "x"}, {"action": "create_task", "title": ""}, {"action": "create_task", "title": "x" * 501},
    {"action": "create_task", "title": "x", "priority": "urgent"}, {"action": "create_task", "title": "x", "deadline_hours": "-1"},
    {"action": "create_task", "title": "x", "deadline_hours": "abc"}, {"action": "create_task", "title": "x", "assignee_id": "not-uuid"},
    {"action": "notify", "title": "x"}, {"action": "notify", "title": "x", "text": "y", "audience": "everyone"},
    {"action": "notify", "title": "x", "text": "y", "audience": "user:zzz"}, {"event": "bad event!", "action": "notify", "title": "x", "text": "y"},
    "not a dict",
])
def test_validate_rule_rejects(bad):
    with pytest.raises(ValueError):
        il.validate_rule(bad)


def test_rule_count_limit_and_shape():
    with pytest.raises(ValueError):
        il.validate_rules([valid_task_rule()] * (il.MAX_RULES + 1))
    with pytest.raises(ValueError):
        il.validate_rules({"a": 1})


# ---------------- аналітика ----------------
def actor(role="member", dept=None):
    return Actor(user_id=uuid.uuid4(), org_id=ORG, is_owner=role == "owner", department_id=dept, is_dept_head=role == "head")


def test_week_starts_are_mondays_ending_this_week():
    ws = ah.week_starts(dt.date(2026, 11, 26), 4)  # четвер
    assert ws[-1] == dt.date(2026, 11, 23) and all(d.weekday() == 0 for d in ws)
    assert [ws[i + 1] - ws[i] for i in range(3)] == [dt.timedelta(weeks=1)] * 3


def test_bar_geometry_scales_to_peak_and_handles_empty():
    g = ah.bar_geometry([4, 2], [1, 0], width=200, height=124, pad=24)
    assert g[0]["h_a"] == 100.0 and g[0]["h_b"] == 25.0 and g[1]["h_b"] == 0.0
    assert g[0]["y_a"] + g[0]["h_a"] == 100.0  # стовпчики стоять на одній базовій лінії
    assert ah.bar_geometry([], []) == []
    assert ah.bar_geometry([0, 0], [0, 0])[0]["h_a"] == 0.0  # без ділення на нуль


@pytest.mark.parametrize("raw,expected", [("=SUM(A1)", "'=SUM(A1)"), ("+1", "'+1"), ("-1", "'-1"), ("@cmd", "'@cmd"),
                                          ("\tx", "'\tx"), ("звичайний текст", "звичайний текст"), (None, ""), (5, "5")])
def test_csv_injection_protection(raw, expected):
    assert ah.csv_cell(raw) == expected


def test_analytics_access_and_scope():
    assert ah.can_view_analytics(actor("owner")) and ah.can_view_analytics(actor("head", D1))
    assert not ah.can_view_analytics(actor("member", D1))
    assert ah.analytics_department(actor("owner"), D2) == D2 and ah.analytics_department(actor("owner"), None) is None
    assert ah.analytics_department(actor("head", D1), D2) == D1  # голова відділу не може обрати чужий відділ
    assert ah.pct(2, 3) == 67 and ah.pct(0, 0) == 0


# ---------------- журнал ----------------
def test_every_audited_action_has_a_label():
    root = Path(__file__).parent.parent / "app"
    found = set()
    for f in glob.glob(str(root / "**/*.py"), recursive=True):
        found |= set(re.findall(r'record\(\s*session,\s*[\w.]+,\s*"([a-z_]+\.[a-z_]+)"', Path(f).read_text(), re.S))
    assert len(found) > 25  # сканер справді щось знаходить
    assert not sorted(a for a in found if a not in labels.ACTION_LABELS), "немає підпису в audit/labels.py"
    assert all(f"task.{a}" in labels.ACTION_LABELS for a in rules.ACTIONS)  # динамічні task.<дія>


def test_summaries_and_categories():
    assert labels.label("task.accept") == "Завдання прийнято" and labels.label("zzz.unknown") == "zzz.unknown"
    s = labels.summarize("task.updated", {"title": ["a", "b"], "deadline": ["x", "y"]})
    assert "deadline" in s and "title" in s
    assert "in_progress → in_review" in labels.summarize("task.submit", {"from": "in_progress", "to": "in_review"})
    assert labels.summarize("x.y", None) == "" and len(labels.summarize("x.y", {"note": "я" * 500})) <= 160
    assert labels.CATEGORIES["all"][1] is None and "task." in labels.CATEGORIES["tasks"][1]


# ---------------- VAPID ----------------
def test_vapid_keys_shape_and_consistency():
    priv, pub = vapid.generate_keys()
    raw_priv, raw_pub = vapid._unb64u(priv), vapid._unb64u(pub)
    assert len(raw_priv) == 32 and len(raw_pub) == 65 and raw_pub[0] == 4  # нестиснута точка P-256
    assert "=" not in priv and "=" not in pub
    assert vapid.public_from_private(priv) == pub
    assert vapid.generate_keys()[0] != priv


def test_service_worker_handles_push_without_caching_pages():
    sw = (Path(__file__).parent.parent / "app/web/static/sw.js").read_text()
    assert 'addEventListener("push"' in sw and 'addEventListener("notificationclick"' in sw
    assert 'startsWith("/")' in sw  # посилання з push відкриваються лише в межах сайту
    assert 'req.mode === "navigate"' in sw and "cache.put(req, res.clone())" in sw
    assert sw.count("cache.put(") == 1  # кешується лише статика
