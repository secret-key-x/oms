"""Рендер усіх сторінок з імітованими даними: ловить помилки шаблонів без бази та сервера."""
import datetime as dt
import types
import uuid
from pathlib import Path

import jinja2

from app.modules.dashboard import calendar_utils as cu
from app.web.templating import register

env = jinja2.Environment(loader=jinja2.FileSystemLoader(Path(__file__).parent.parent / "app/web/templates"), autoescape=True)
register(env)

NOW = dt.datetime.now(dt.timezone.utc)
TODAY = dt.date(2026, 11, 26)
BASE = dict(me=types.SimpleNamespace(first_name="Олеся", last_name="М"), csrf="t", flash_msg=None, flash_err=None, tz="Europe/Kyiv")
STATS = dict(total=4, done=1, open=3, overdue=1, help=1, pct=25)


def task(title, status="in_progress"):
    return types.SimpleNamespace(id=uuid.uuid4(), title=title, status=status, priority="critical",
                                 deadline=NOW + dt.timedelta(days=1), parent_task_id=None, description=None,
                                 requires_report=False, curator_id=None)


def item(title):
    return {"task": task(title), "assignees": [{"name": "І П", "status": "accepted"}], "progress": (1, 2),
            "parent_title": None, "overdue": True}


def render(name, **ctx):
    return env.get_template(name).render(**{**BASE, **ctx})


def home_ctx(**dash):
    d = {"today": TODAY, "my": {"open": 3, "late": 1, "pending": [], "overdue": [], "upcoming": []}, "dept": None, "org": None}
    d.update(dash)
    return d


def test_home_owner_sections_and_escaping():
    org = {"total": 4, "done": 1, "pct": 25, "overdue": 1, "help": 1, "members": 12,
           "departments": [{"id": uuid.uuid4(), "name": "Медіа", **STATS}, {"id": None, "name": "Без відділу", **STATS}],
           "critical": [item("Критичне")], "birthdays": [{"name": "Дацюк Гордій", "group": "МТЕМ-11", "username": "g_1030", "department": "Медіа"}]}
    dash = home_ctx(org=org, my={"open": 3, "late": 1, "pending": [item("<b>Чекає</b>")], "overdue": [item("Прострочене")], "upcoming": []})
    out = render("home.html", path="/", actor=types.SimpleNamespace(is_owner=True, is_dept_head=False), dash=dash)
    assert "&lt;b&gt;Чекає&lt;/b&gt;" in out and "<b>Чекає</b>" not in out
    for text in ("Прогрес відділів", "Критичні проблеми", "Дацюк Гордій", "Очікують вашої відповіді", "Не реалізовано: заходів"):
        assert text in out


def test_home_head_and_member_see_only_their_sections():
    dept = {"id": uuid.uuid4(), "name": "Медіа", "members": 5, **STATS, "attention": [item("Увага")]}
    head = render("home.html", path="/", actor=types.SimpleNamespace(is_owner=False, is_dept_head=True), dash=home_ctx(dept=dept))
    assert "Мій відділ: Медіа" in head and "Прогрес відділів" not in head and "Дні народження" not in head
    member = render("home.html", path="/", actor=types.SimpleNamespace(is_owner=False, is_dept_head=False), dash=home_ctx())
    assert "Мій відділ" not in member and "Критичні проблеми" not in member and "Очікують вашої відповіді" not in member


def calendar_ctx(by_day):
    return {"year": 2026, "month": 11, "title": "Листопад 2026", "weeks": cu.month_weeks(2026, 11), "by_day": by_day, "today": TODAY,
            "weekdays": cu.WEEKDAYS_SHORT_UK, "prev": "2026-10", "next": "2026-12", "current": "2026-11",
            "agenda": [{"day": d, "label": cu.format_day(d), "entries": v} for d, v in sorted(by_day.items())], "total": len(by_day)}


def test_calendar_grid_agenda_and_overflow():
    tid = uuid.uuid4()
    day = [{"kind": "task", "id": tid, "title": "Зустріч <i>1</i>", "status": "in_progress", "overdue": False, "time": "18:00", "assignees": []},
           {"kind": "birthday", "title": "Дацюк Гордій"}] + [
        {"kind": "task", "id": tid, "title": f"Т{i}", "status": "done", "overdue": False, "time": "09:00", "assignees": []} for i in range(3)]
    cal = calendar_ctx({TODAY: day})
    out = render("calendar.html", path="/calendar", actor=None, cal=cal, scope="mine")
    assert "Зустріч &lt;i&gt;1&lt;/i&gt;" in out and "ще 2" in out and "Чт, 26 листопада" in out and "День народження" in out
    assert out.count('role="gridcell"') == len(cal["weeks"]) * 7


def test_calendar_empty_month():
    out = render("calendar.html", path="/calendar", actor=None, cal=calendar_ctx({}), scope="managed")
    assert "подій немає" in out


def test_tasks_page_fab_only_for_creators():
    ctx = dict(path="/tasks", items=[item("Т")], total=1, scope="mine", status="open", q="", page=1, pages=1, actor=None)
    assert 'class="fab"' in render("tasks.html", can_create=True, **ctx)
    assert 'class="fab"' not in render("tasks.html", can_create=False, **ctx)


def test_settings_has_install_button_and_login_has_pwa_tags():
    view = {"department_name": None, "group_name": None, "telegram_status": "unlinked", "telegram_username": None}
    out = render("settings.html", path="/settings", actor=None, api_keys=[], view=view, valid_scopes=(), can_keys=False, new_key=None)
    assert "data-install" in out
    login = render("login.html", me=None, csrf="", path="/login", login_csrf="x")
    assert "manifest.webmanifest" in login and "apple-touch-icon" in login


def test_task_detail_escapes_user_text():
    t = task("Зустріч <i>з ветераном</i>")
    t.description = "<script>alert(1)</script>"
    detail = {"task": t, "ctx": types.SimpleNamespace(is_subtask=False), "actions": ["submit", "decline"], "department_name": "Медіа",
              "parent": None, "overdue": False, "author": "А", "curator": None, "assignees": [], "children": [],
              "comments": [{"who": "А", "kind": "problem", "body": "<b>x</b>", "at": NOW}], "history": [], "can_manage": False,
              "can_create_sub": False}
    out = render("task_detail.html", path="/tasks/x", actor=None, d=detail, people=[], people_all=[], depts=[])
    assert "<script>alert(1)</script>" not in out and "&lt;b&gt;x&lt;/b&gt;" in out and 'name="note"' in out


# ---------------- Етап 5 ----------------
def owner():
    return types.SimpleNamespace(is_owner=True, is_dept_head=False)


def test_nav_shows_unread_and_role_links():
    out = render("notifications.html", path="/notifications", actor=owner(), unread=3, rows=[], total=0, page=1, pages=1)
    assert 'class="count">3<' in out and 'href="/integrations"' in out and 'href="/announcements"' in out
    member = render("notifications.html", path="/notifications", actor=types.SimpleNamespace(is_owner=False, is_dept_head=False),
                    unread=0, rows=[], total=0, page=1, pages=1)
    assert 'href="/integrations"' not in member and 'href="/announcements"' not in member and 'class="count"' not in member
    assert "data-authed" in member


def test_notifications_list_escapes_and_marks_unread():
    n = types.SimpleNamespace(id=uuid.uuid4(), title="Нове <b>завдання</b>", body="Текст <script>x</script>", read_at=None, created_at=NOW)
    read = types.SimpleNamespace(id=uuid.uuid4(), title="Старе", body="б", read_at=NOW, created_at=NOW)
    out = render("notifications.html", path="/notifications", actor=owner(), unread=1, rows=[n, read], total=2, page=1, pages=1)
    assert "&lt;b&gt;завдання&lt;/b&gt;" in out and "<script>x</script>" not in out
    assert out.count("notif unread") == 1 and "Позначити все прочитаним" in out


def endpoint(**kw):
    base = dict(id=uuid.uuid4(), name="Бот", url="https://bot.example.com/hook", events=[], only_linked=True, is_active=True)
    base.update(kw)
    return types.SimpleNamespace(**base)


def delivery(status, **kw):
    d = types.SimpleNamespace(id=uuid.uuid4(), created_at=NOW, event="task.assigned", status=status, attempts=2,
                              last_status_code=500, last_error="HTTP 500")
    for k, v in kw.items():
        setattr(d, k, v)
    return {"d": d, "endpoint": "Бот"}


def integrations_ctx(**kw):
    from app.modules.notifications import events
    ctx = dict(path="/integrations", actor=owner(), endpoints=[endpoint()], deliveries=[delivery("failed"), delivery("delivered")],
               event_labels=events.EVENT_LABELS, secrets_ok=True, allow_private=False, base_url="https://oms.example.com",
               new_secret=None, form={}, inbound_endpoints=[], inbound_events=[], people=[], depts=[],
               priorities=("low", "normal", "high", "critical"), new_inbound=None, inbound_form={})
    ctx.update(kw)
    return ctx


def test_integrations_page_states():
    out = render("integrations.html", **integrations_ctx())
    assert "Журнал доставки" in out and "Повторити" in out and out.count("Повторити") == 1  # лише для помилкових
    assert "Вхідних webhook ще немає" in out and "task.assigned" in out
    assert "SECRETS_KEY" not in out and "whsec_" not in out
    warn = render("integrations.html", **integrations_ctx(secrets_ok=False, base_url="", allow_private=True))
    assert "SECRETS_KEY" in warn and "PUBLIC_BASE_URL" in warn and "WEBHOOK_ALLOW_PRIVATE" in warn


def test_integrations_shows_new_secret_once_and_keeps_form_on_error():
    out = render("integrations.html", **integrations_ctx(new_secret="whsec_abc123"))
    assert "whsec_abc123" in out
    err = render("integrations.html", **integrations_ctx(form={"name": "Мій <бот>", "url": "http://x"}, flash_err="Некоректна адреса"))
    assert "Мій &lt;бот&gt;" in err and 'value="http://x"' in err and "Некоректна адреса" in err


def test_announcements_form_owner_vs_head():
    dept = types.SimpleNamespace(id=uuid.uuid4(), name="Медіа")
    own = render("announcements.html", path="/announcements", actor=owner(), depts=[dept], form={})
    assert "Усім учасникам" in own and "Відділ: Медіа" in own
    head = render("announcements.html", path="/announcements", actor=types.SimpleNamespace(is_owner=False, is_dept_head=True),
                  depts=[dept], form={"title": "<i>Збори</i>"})
    assert "Усім учасникам" not in head and "&lt;i&gt;Збори&lt;/i&gt;" in head


def test_settings_new_cards():
    view = {"department_name": None, "group_name": None, "telegram_status": "unlinked", "telegram_username": None}
    base = dict(path="/settings", actor=owner(), api_keys=[], view=view, valid_scopes=(), new_key=None, bot_enabled=False,
                birthday_cfg={"enabled": True, "hour": 7, "days_before": 2})
    out = render("settings.html", can_keys=True, **base)
    assert "Дні народження" in out and 'value="2"' in out and "Автоматично створювати завдання" in out
    assert 'name="bot_enabled" value="1" checked' not in out  # вимкнено
    plain = render("settings.html", can_keys=False, **{**base, "bot_enabled": True})
    assert "Дні народження" not in plain and 'name="bot_enabled" value="1" checked' in plain


def test_login_has_telegram_error_placeholder():
    out = render("login.html", me=None, csrf="", path="/login", login_csrf="x")
    assert 'id="tg-error"' in out and "telegram.js" in out


# ---------------- Етап 6 ----------------
def inbound_endpoint(**kw):
    base = dict(id=uuid.uuid4(), name="GitHub", token_prefix="abc123", is_active=True, sig_scheme="hmac_sha256",
                sig_header="X-Hub-Signature-256", event_source="header:x-github-event", dedup_source=None,
                rules=[{"event": "push", "action": "create_task", "title": "Збірка {{ repo }} <b>впала</b>"},
                       {"event": "*", "action": "notify", "title": "Сповіщення", "text": "т", "audience": "all"}])
    base.update(kw)
    return types.SimpleNamespace(**base)


def inbound_event(status, **kw):
    ev = types.SimpleNamespace(id=uuid.uuid4(), received_at=NOW, event_type="push", signature_ok=True, status=status, attempts=1,
                               result=[{"rule": 0, "ok": True, "result": "task:1"}], error=None)
    for k, v in kw.items():
        setattr(ev, k, v)
    return {"e": ev, "endpoint": "GitHub"}


def test_inbound_section_rules_events_and_one_time_secret():
    ctx = integrations_ctx(inbound_endpoints=[inbound_endpoint()],
                           inbound_events=[inbound_event("failed", error="помилка"), inbound_event("processed"),
                                           inbound_event("failed", signature_ok=False)],
                           new_inbound={"name": "GitHub", "url": "https://oms.example.com/hooks/in/TOKEN123", "secret": "whsec_inb"})
    out = render("integrations.html", **ctx)
    assert "https://oms.example.com/hooks/in/TOKEN123" in out and "whsec_inb" in out
    assert "Збірка {{ repo }} &lt;b&gt;впала&lt;/b&gt;" in out  # шаблони правил показуються як текст і екрануються
    assert "Створити завдання" in out and "Надіслати сповіщення" in out
    assert out.count("/integrations/inbound-events/") == 1  # «Повторити» лише для збою обробки, не для відхиленого підпису
    assert "/hooks/in/abc123…" in out
    plain = render("integrations.html", **integrations_ctx(inbound_endpoints=[inbound_endpoint()]))
    assert "whsec_inb" not in plain and "TOKEN123" not in plain


def analytics_data(**kw):
    from app.modules.analytics import helpers as h
    created, done = [3, 5, 0, 2], [1, 4, 0, 2]
    a = {"days": 30, "kpi": {"created": 10, "completed": 7, "open": 4, "overdue": 2, "help": 1, "on_time_pct": 67,
                             "with_deadline": 6, "avg_days": 2.5, "declines": 3},
         "statuses": [{"key": "done", "label": "Виконано", "n": 7}, {"key": "created", "label": "Створено", "n": 2}], "status_max": 7,
         "weekly": {"labels": ["02.11", "09.11", "16.11", "23.11"], "created": created, "done": done, "bars": h.bar_geometry(created, done)},
         "departments": [{"id": uuid.uuid4(), "name": "Медіа <b>", "open": 2, "overdue": 1, "completed": 3, "on_time_pct": 50}],
         "people": [{"name": "Іваненко Іван", "open": 2, "overdue": 1, "done": 3, "declined": 0}]}
    a.update(kw)
    return a


def test_analytics_page_numbers_chart_and_scope_controls():
    dept = types.SimpleNamespace(id=uuid.uuid4(), name="Медіа")
    out = render("analytics.html", path="/analytics", actor=owner(), a=analytics_data(), days=30, periods=(30, 90, 180), depts=[dept],
                 selected_dept=None, scope_name=None)
    assert "67%" in out and "Відхилень виконавцями" in out and out.count('class="bar-') == 8 and "Експорт у CSV" in out
    assert "Медіа &lt;b&gt;" in out and "Уся організація" in out
    head = render("analytics.html", path="/analytics", actor=types.SimpleNamespace(is_owner=False, is_dept_head=True),
                  a=analytics_data(departments=[]), days=90, periods=(30, 90, 180), depts=[], selected_dept=dept.id, scope_name="Медіа")
    assert "Аналітика: Медіа" in head and "Уся організація" not in head and "<h2>Відділи</h2>" not in head
    assert "department=" in head  # експорт зберігає вибраний відділ


def test_audit_page_filters_links_and_escaping():
    entries = [{"at": NOW, "who": "Лова <i>Голова</i>", "label": "Створено завдання", "action": "task.created", "summary": "title: Т",
                "link": "/tasks/123"}, {"at": NOW, "who": "Система", "label": "Створено API-ключ", "action": "api_key.created",
                                         "summary": "", "link": None}]
    ctx = dict(path="/audit", actor=owner(), entries=entries, total=120, page=2, pages=3, category="tasks", actor_filter="",
               date_from="2026-11-01", date_to="", categories={"all": "Усе", "tasks": "Завдання"}, actors=[{"id": uuid.uuid4(), "name": "Лова Голова"}])
    out = render("audit.html", **ctx)
    assert 'href="/tasks/123"' in out and "Лова &lt;i&gt;Голова&lt;/i&gt;" in out and "<i>Голова</i>" not in out
    assert "page=1" in out and "page=3" in out and "category=tasks" in out and 'value="2026-11-01"' in out
    assert 'option value="tasks" selected' in out


def test_settings_push_card_and_new_links():
    view = {"department_name": None, "group_name": None, "telegram_status": "unlinked", "telegram_username": None}
    out = render("settings.html", path="/settings", actor=owner(), api_keys=[], view=view, valid_scopes=(), can_keys=True,
                 new_key=None, bot_enabled=True, birthday_cfg={"enabled": True, "hour": 7, "days_before": 0})
    assert "data-push" in out and 'id="push-csrf"' in out and 'href="/analytics"' in out and 'href="/audit"' in out


# ---------------- Етап 7: проєкти ----------------
def project_obj(**kw):
    base = dict(id=uuid.uuid4(), name="Зустріч <b>з ветераном</b>", description="Опис", color="teal", status="active",
                lead_id=uuid.uuid4(), department_id=None, deadline=dt.date(2026, 12, 25))
    base.update(kw)
    return types.SimpleNamespace(**base)


def project_row(project=None, **kw):
    row = {"project": project or project_obj(), "stats": {"total": 6, "done": 2, "open": 4, "overdue": 1, "help": 1, "pct": 33},
           "health": "risk", "health_label": "Є ризики", "health_class": "warn", "lead": "Лова Голова", "department": "Медіа"}
    row.update(kw)
    return row


def card(title, status, moves=None, **kw):
    import json
    moves = moves if moves is not None else []
    c = {"task": task(title, status), "overdue": False, "assignees": [{"name": "Іваненко Іван", "initials": "ІІ", "status": "accepted"}],
         "progress": (1, 3), "moves": moves, "moves_json": json.dumps({m["to"]: {"action": m["action"], "note": m["note"]} for m in moves}, ensure_ascii=False)}
    c.update(kw)
    return c


def board_ctx(manage=True, can_add=True, cols=None):
    from app.modules.projects import rules as pr
    cards = {"created": [card("Нове завдання", "created", [{"to": "in_progress", "label": "У роботі", "action": "start", "note": "none"},
                                                           {"to": "cancelled", "label": "Скасовано", "action": "cancel", "note": "optional"}])],
             "in_progress": [card("У процесі <i>x</i>", "in_progress", [{"to": "needs_help", "label": "Потребує допомоги", "action": "need_help", "note": "required"}])],
             "done": [card("Зроблено", "done")]}
    columns = cols or [{"status": s, "label": s, "cards": cards.get(s, [])} for s in pr.BOARD_COLUMNS]
    return dict(path="/projects/x", actor=owner(), view="board", colors=pr.COLORS, depts=[], priorities=("low", "normal", "high", "critical"),
                filters={"mine": False, "assignee": None, "priority": "", "overdue": False, "cancelled": False, "q": ""},
                b={"info": project_row(), "project": project_obj(), "manage": manage, "can_add": can_add, "columns": columns, "total_cards": 3,
                   "truncated": False, "people": [{"id": uuid.uuid4(), "name": "Петренко Петро"}]})


def test_projects_page_cards_form_and_escaping():
    from app.modules.projects import rules as pr
    out = render("projects.html", path="/projects", actor=owner(), rows=[project_row()], status="active", can_create=True,
                 people=[{"id": uuid.uuid4(), "name": "Петренко Петро"}], depts=[], colors=pr.COLORS,
                 status_labels={**pr.STATUS_LABELS, "all": "Усі"}, templates={k: v[0] for k, v in pr.TEMPLATES.items()})
    assert "Зустріч &lt;b&gt;з ветераном&lt;/b&gt;" in out and "pc-teal" in out and "Є ризики" in out and "25.12.2026" in out
    assert "Організація заходу" in out and 'name="template"' in out and "прострочено: 1" in out
    empty = render("projects.html", path="/projects", actor=types.SimpleNamespace(is_owner=False, is_dept_head=False), rows=[], status="active",
                   can_create=False, people=[], depts=[], colors=pr.COLORS, status_labels=pr.STATUS_LABELS, templates={})
    assert "Новий проєкт" not in empty and "Активних проєктів немає" in empty


def test_board_columns_cards_moves_and_drag_markup():
    out = render("project_board.html", **board_ctx())
    assert out.count('class="bcol"') == 6 and 'data-status="in_progress"' in out and 'id="board-move-form"' in out
    assert out.count("draggable=true") == 2  # тільки картки, які можна кудись перемістити
    assert "У процесі &lt;i&gt;x&lt;/i&gt;" in out and "<i>x</i>" not in out
    assert "(потрібне пояснення)" in out and "+ Додати завдання" in out and "Налаштування проєкту" in out
    import html as htmllib, re
    raw = re.search(r"data-moves='([^']*needs_help[^']*)'", out).group(1)
    moves = __import__("json").loads(htmllib.unescape(raw))  # атрибут екранований, але браузер поверне чистий JSON
    assert moves == {"needs_help": {"action": "need_help", "note": "required"}}
    assert out.index("Нове завдання") < out.index('data-status="in_progress"') < out.index("У процесі")


def test_board_for_participant_has_no_management_controls():
    out = render("project_board.html", **board_ctx(manage=False, can_add=False))
    assert "Налаштування проєкту" not in out and "+ Додати завдання" not in out and "Ви бачите лише завдання, у яких берете участь" in out


def test_board_list_view_and_cancelled_column():
    ctx = board_ctx()
    ctx["view"] = "list"
    out = render("project_board.html", **ctx)
    assert 'class="bcol"' not in out and "Нове завдання" in out and "Зроблено" in out and 'id="board-move-form"' not in out
    from app.modules.projects import rules as pr
    cols = [{"status": s, "label": s, "cards": []} for s in (*pr.BOARD_COLUMNS, "cancelled")]
    assert render("project_board.html", **board_ctx(cols=cols)).count('class="bcol"') == 7


def test_navigation_has_projects_and_dashboard_widget():
    out = render("home.html", path="/", actor=owner(), dash=home_ctx(projects=[project_row()]))
    assert 'href="/projects"' in out and "Усі проєкти" in out and "Зустріч &lt;b&gt;" in out
    assert out.count('href="/projects"') >= 3  # меню, нижня навігація, віджет
    assert "Проєкти</span>" in out  # нижня навігація: Головна, Проєкти, Завдання, Календар, Профіль
    assert 'href="/members"' not in out.split('class="tabbar"')[1]  # «Команда» переїхала в Профіль


def test_task_pages_show_project():
    t = task("Завдання")
    detail = {"task": t, "ctx": types.SimpleNamespace(is_subtask=False), "actions": [], "department_name": None, "parent": None,
              "overdue": False, "author": "А", "curator": None, "assignees": [], "children": [], "comments": [], "history": [],
              "can_manage": True, "can_create_sub": False, "project": {"id": uuid.uuid4(), "name": "Мій <проєкт>", "color": "blue"}}
    out = render("task_detail.html", path="/tasks/x", actor=owner(), d=detail, people=[], people_all=[], depts=[],
                 projects_list=[project_obj(name="Інший")])
    assert "Мій &lt;проєкт&gt;" in out and "Проєкт завдання" in out and "Інший" in out
    new = render("task_new.html", path="/tasks/new", actor=owner(), form={}, people=[], depts=[], projects_list=[project_obj()])
    assert 'name="project_id"' in new


def test_analytics_shows_project_table():
    out = render("analytics.html", path="/analytics", actor=owner(), a=analytics_data(departments=[]), days=30, periods=(30, 90, 180),
                 depts=[], selected_dept=None, scope_name=None, project_rows=[project_row()])
    assert "<h2>Проєкти</h2>" in out and "33% (2/6)" in out and "25.12.2026" in out
