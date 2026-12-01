import datetime as dt
import uuid

import pytest

from app.modules.birthdays.settings import parse_settings
from app.modules.notifications import events, reminders
from app.modules.webhooks import outcome, signing, urls

UTC = dt.timezone.utc
D = dt.datetime(2026, 12, 10, 12, 0, tzinfo=UTC)


# ---- підпис ----
def test_signature_roundtrip_and_tamper():
    body = '{"a":1}'.encode()
    sig = signing.sign("whsec_x", 1000, body)
    assert sig.startswith("sha256=")
    assert signing.verify("whsec_x", "1000", sig, body, now=1100)
    assert not signing.verify("whsec_x", "1000", sig, body + b" ", now=1100)  # тіло змінено
    assert not signing.verify("other", "1000", sig, body, now=1100)  # інший секрет
    assert not signing.verify("whsec_x", "1001", sig, body, now=1100)  # інший час


def test_signature_replay_window_and_garbage():
    body = b"{}"
    sig = signing.sign("s", 1000, body)
    assert not signing.verify("s", "1000", sig, body, tolerance_seconds=300, now=1400)
    assert signing.verify("s", "1000", sig, body, tolerance_seconds=300, now=1299)
    for bad_ts in (None, "", "abc"):
        assert not signing.verify("s", bad_ts, sig, body, now=1000)
    assert not signing.verify("s", "1000", "", body, now=1000)
    assert not signing.verify("s", "1000", None, body, now=1000)


# ---- адреси та SSRF ----
@pytest.mark.parametrize("ip", ["127.0.0.1", "10.1.2.3", "172.16.0.5", "192.168.1.1", "169.254.169.254", "100.64.0.1",
                                "0.0.0.0", "::1", "fe80::1", "fc00::1", "::ffff:127.0.0.1", "224.0.0.1"])
def test_blocked_ips(ip):
    assert urls.is_blocked_ip(ip)


@pytest.mark.parametrize("ip", ["8.8.8.8", "1.1.1.1", "93.184.216.34", "2606:4700:4700::1111"])
def test_public_ips_allowed(ip):
    assert not urls.is_blocked_ip(ip)


def test_url_syntax():
    assert urls.validate_url_syntax(" https://bot.example.com:8443/hook?x=1 ") == "https://bot.example.com:8443/hook?x=1"
    for bad in ("ftp://x.com/a", "javascript:alert(1)", "https://", "bot.example.com", "https://user:pw@x.com/",
                "https://x.com:99999/", "https://x.com/" + "a" * 600, ""):
        with pytest.raises(ValueError):
            urls.validate_url_syntax(bad)


# ---- повтори ----
def test_backoff_grows_and_ends():
    delays = [outcome.next_delay(i) for i in range(1, outcome.MAX_ATTEMPTS)]
    assert delays == sorted(delays) and delays[0] == 30 and None not in delays
    assert outcome.next_delay(outcome.MAX_ATTEMPTS) is None and outcome.next_delay(0) is None


def test_decide_outcome():
    assert outcome.decide_outcome(1, 200) == ("delivered", None)
    assert outcome.decide_outcome(1, 204) == ("delivered", None)
    assert outcome.decide_outcome(1, 500) == ("pending", 30)
    assert outcome.decide_outcome(2, None) == ("pending", 120)  # мережева помилка
    assert outcome.decide_outcome(1, 404) == ("failed", None)  # повторювати марно
    assert outcome.decide_outcome(1, 429) == ("pending", 30)
    assert outcome.decide_outcome(outcome.MAX_ATTEMPTS, 503) == ("failed", None)
    assert outcome.decide_outcome(1, 301) == ("pending", 30)  # редіректи не відстежуємо, вважаємо збоєм


# ---- кроки нагадувань ----
def test_reminder_steps_follow_deadline():
    h = lambda x: dt.timedelta(hours=x)
    assert reminders.due_step(D - h(30), D) is None
    assert reminders.due_step(D - h(24), D) == (1, "r24")
    assert reminders.due_step(D - h(5), D) == (1, "r24")
    assert reminders.due_step(D - h(2), D) == (2, "r2")
    assert reminders.due_step(D, D) == (3, "overdue")
    assert reminders.due_step(D + h(11), D) == (3, "overdue")
    assert reminders.due_step(D + h(12), D) == (4, "overdue_repeat")
    assert reminders.due_step(D + h(24 * 30), D) == (4, "overdue_repeat")  # після останнього кроку нових немає


def test_late_created_task_skips_missed_steps():
    assert reminders.due_step(D - dt.timedelta(minutes=30), D) == (2, "r2")  # 24-годинне вже не потрібне


# ---- тексти та формат ----
def test_every_event_has_text_and_label():
    for ev in events.EVENT_TYPES:
        title, text = events.render_message(ev, title="Зустріч", actor="Петренко П.", note="причина", deadline="01.12.2026 18:00")
        assert title and text, ev


def test_message_details():
    _, t = events.render_message("task.assigned", title="Зустріч", deadline="01.12.2026 18:00")
    assert "«Зустріч»" in t and "01.12.2026 18:00" in t
    _, t = events.render_message("task.declined", title="Т", actor="Іваненко І.", note="немає часу")
    assert "Іваненко І." in t and "немає часу" in t
    assert "двох годин" in events.render_message("task.deadline_reminder", title="Т", deadline="x", step="r2")[1]
    assert "доби" in events.render_message("task.deadline_reminder", title="Т", deadline="x", step="r24")[1]
    assert "досі" in events.render_message("task.overdue", title="Т", deadline="x", step="overdue_repeat")[1]
    assert events.render_message("announcement", title="Збори", note="О 18:00 у залі") == ("Збори", "О 18:00 у залі")
    assert "Дацюк Гордій" in events.render_message("birthday.today", title="Дацюк Гордій")[1]
    assert events.render_message("zzz", title="Т")[0] == "zzz"  # невідома подія не падає


def test_long_text_is_clipped_and_whitespace_collapsed():
    _, t = events.render_message("task.rejected", title="Т", note="x" * 1000)
    assert len(t) < 500 and t.endswith("…")
    assert "\n" not in events.render_message("task.rejected", title="Т", note="a\n\nb")[1]


def test_payload_shape():
    eid = uuid.uuid4()
    p = events.build_payload(event_id=eid, event="task.assigned", created_at=D, org={"id": "o", "slug": "my-org"},
                             recipient={"user_id": "u", "telegram_id": 123, "telegram_linked": True},
                             title="Нове завдання", text="Текст", url="https://x/tasks/1", data={"task": {"id": "1"}})
    assert p["version"] == 1 and p["id"] == str(eid) and p["type"] == "task.assigned"
    assert p["created_at"] == "2026-12-10T12:00:00Z"
    assert p["recipient"]["telegram_id"] == 123 and p["message"] == {"title": "Нове завдання", "text": "Текст", "url": "https://x/tasks/1"}


# ---- налаштування днів народження ----
def test_birthday_settings_defaults_and_clamping():
    assert parse_settings(None) == {"enabled": True, "hour": 7, "days_before": 0}
    assert parse_settings({"enabled": False, "hour": 99, "days_before": -3}) == {"enabled": False, "hour": 23, "days_before": 0}
    assert parse_settings({"hour": "abc", "days_before": "2"}) == {"enabled": True, "hour": 7, "days_before": 2}
    assert parse_settings("junk") == {"enabled": True, "hour": 7, "days_before": 0}
