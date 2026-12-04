import datetime as dt
import re
import uuid

import httpx
from sqlalchemy import func, select

from app.core.ratelimit import RateLimiter
from app.models import AuditLog, Meeting, MeetingResponse
from tests.integration.test_notifications import events_of


def future(n: int) -> str:
    return (dt.date.today() + dt.timedelta(days=n)).isoformat()


async def make_meeting(client, headers, **kw) -> uuid.UUID:
    data = {"title": "Збори команди", "kind": "team", "date_from": future(3), "date_to": future(4),
            "start_hour": "9", "end_hour": "12", "step": "60", "show_results": "1", **kw}
    data = {k: v for k, v in data.items() if v is not None}
    r = await client.post("/meetings", data=data, headers=headers)
    assert r.status_code == 303 and "msg=meeting_created" in r.headers["location"], r.text
    return uuid.UUID(re.search(r"/meetings/([0-9a-f-]{36})", r.headers["location"]).group(1))


def anon():
    """Окремий клієнт без cookie: відвідувач без входу."""
    from app.main import app
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


async def token_of(db) -> str:
    return (await db.execute(select(Meeting.token))).scalar_one()


# ---------------- командні опитування ----------------
async def test_team_meeting_flow_visibility_notifications_and_finalize(client, seed, db):
    org = await seed.org()
    d1, d2 = await seed.dept(org, "Медіа"), await seed.dept(org, "Організаційний")
    owner = await seed.user(org, role="owner")
    head1 = await seed.user(org, "Г", "Голова", dept=d1, head=True)
    m1, m2 = await seed.user(org, "С", "Свій", dept=d1), await seed.user(org, "Ч", "Чужий", dept=d2)
    ho, hh, h1, h2 = [await seed.web_headers(u) for u in (owner, head1, m1, m2)]
    mid = await make_meeting(client, ho, department_id=str(d1.id))

    assert "meeting.created" in await events_of(db, m1.id) and "meeting.created" in await events_of(db, head1.id)
    assert await events_of(db, m2.id) == [] and await events_of(db, owner.id) == []  # автор і чужий відділ не сповіщаються
    assert (await client.get(f"/meetings/{mid}", headers=h1)).status_code == 200
    assert (await client.get(f"/meetings/{mid}", headers=h2)).status_code == 404
    assert "Збори команди" in (await client.get("/meetings", headers=h1)).text
    assert "Збори команди" not in (await client.get("/meetings", headers=h2)).text

    r = await client.post(f"/meetings/{mid}/respond", data={"slot": ["0", "1", "3"]}, headers=h1)
    assert "msg=meeting_saved" in r.headers["location"]
    assert (await client.post(f"/meetings/{mid}/respond", data={"slot": ["0"]}, headers=h2)).status_code == 404
    assert "err=slots_invalid" in (await client.post(f"/meetings/{mid}/respond", data={"slot": ["99"]}, headers=h1)).headers["location"]
    await client.post(f"/meetings/{mid}/respond", data={"slot": ["2"]}, headers=h1)  # зміна відповіді не створює другий рядок
    rows = (await db.execute(select(MeetingResponse.slots, MeetingResponse.name))).all()
    assert len(rows) == 1 and rows[0].slots == [2] and rows[0].name == "Свій С"
    assert "Свій С" in (await client.get(f"/meetings/{mid}", headers=hh)).text

    assert (await client.post(f"/meetings/{mid}/finalize", data={"start": "1", "length": "2"}, headers=h1)).status_code == 403
    assert "err=slots_invalid" in (await client.post(f"/meetings/{mid}/finalize", data={"start": "2", "length": "2"}, headers=hh)).headers["location"]  # через межу днів
    assert "msg=meeting_finalized" in (await client.post(f"/meetings/{mid}/finalize", data={"start": "1", "length": "2"}, headers=hh)).headers["location"]
    db.expire_all()
    m = (await db.execute(select(Meeting))).scalar_one()
    assert (m.status, m.final_start, m.final_slots) == ("closed", 1, 2)
    assert "meeting.finalized" in await events_of(db, m1.id) and "meeting.finalized" not in await events_of(db, head1.id)
    assert "Обрано час" in (await client.get(f"/meetings/{mid}", headers=h1)).text
    assert "err=meeting_closed" in (await client.post(f"/meetings/{mid}/respond", data={"slot": ["0"]}, headers=h1)).headers["location"]
    assert "msg=meeting_reopened" in (await client.post(f"/meetings/{mid}/status", data={"action": "reopen"}, headers=ho)).headers["location"]
    db.expire_all()
    assert (await db.execute(select(Meeting.status, Meeting.final_start))).one() == ("open", None)
    actions = set((await db.execute(select(AuditLog.action))).scalars())
    assert {"meeting.created", "meeting.finalized", "meeting.reopened"} <= actions


async def test_org_wide_poll_and_creation_rules(client, seed, db):
    org = await seed.org()
    d1 = await seed.dept(org, "Медіа")
    owner = await seed.user(org, role="owner")
    head = await seed.user(org, "Г", "Голова", dept=d1, head=True)
    free = await seed.user(org, "В", "Вільний")
    ho, hh, hf = await seed.web_headers(owner), await seed.web_headers(head), await seed.web_headers(free)
    await make_meeting(client, ho)
    assert "meeting.created" in await events_of(db, free.id)  # вся організація
    assert (await client.post(f"/meetings/{(await db.execute(select(Meeting.id))).scalar_one()}/respond", data={"slot": ["0"]}, headers=hf)).status_code == 303

    assert (await client.get("/meetings/new", headers=hf)).status_code == 403
    assert (await client.post("/meetings", data={"title": "х", "date_from": future(2)}, headers=hf)).status_code == 403
    await make_meeting(client, hh, title="Від голови", department_id=str(uuid.uuid4()))  # голова відділу запрошує лише свій відділ
    dept = (await db.execute(select(Meeting.department_id).where(Meeting.title == "Від голови"))).scalar_one()
    assert dept == d1.id


async def test_creation_validation(client, seed, db):
    org = await seed.org()
    ho = await seed.web_headers(await seed.user(org, role="owner"))
    base = {"title": "х", "date_from": future(3), "start_hour": "9", "end_hour": "12", "step": "60"}
    cases = [({"date_from": future(-5)}, "минулому"), ({"date_to": future(1)}, "раніше"), ({"date_from": "not-a-date"}, "коректні дати"),
             ({"end_hour": "9"}, "діапазон"), ({"step": "50"}, "ділитися"),
             ({"step": "custom"}, "свій крок"), ({"step": "custom", "step_custom": "10"}, "від 15 хвилин"), ({"kind": "other"}, "Перевірте"), ({"title": " "}, "Перевірте"),
             ({"start_hour": "abc"}, "Перевірте"), ({"date_from": future(1), "date_to": future(2), "weekdays": []}, None)]
    for patch, text in cases[:-1]:
        r = await client.post("/meetings", data={**base, **patch}, headers=ho)
        assert r.status_code == 400 and text in r.text, (patch, r.text[:300])
    ok = await client.post("/meetings", data={**base, "date_from": future(1), "date_to": future(8), "weekdays": ["0", "1"], "show_results": "1"}, headers=ho)
    assert ok.status_code == 303
    dates = (await db.execute(select(Meeting.dates))).scalar_one()
    assert dates and all(d.weekday() in (0, 1) for d in dates)
    form = await client.post("/meetings", data={**base, "title": "Збережи <мене>", "end_hour": "9"}, headers=ho)
    assert "Збережи &lt;мене&gt;" in form.text  # форма зберігає введене й екранує


async def test_isolation_delete_and_private_visibility(client, seed, db):
    a, b = await seed.org("a"), await seed.org("b")
    owner_a, owner_b = await seed.user(a, role="owner"), await seed.user(b, role="owner")
    member = await seed.user(a, "М", "Звичайний")
    ha, hb, hm = await seed.web_headers(owner_a), await seed.web_headers(owner_b), await seed.web_headers(member)
    team = await make_meeting(client, ha, title="Командне")
    pub = await make_meeting(client, ha, title="Публічне", kind="public")
    for mid in (team, pub):
        assert (await client.get(f"/meetings/{mid}", headers=hb)).status_code == 404
        assert (await client.post(f"/meetings/{mid}/delete", headers=hb)).status_code == 404
    assert (await client.get(f"/meetings/{pub}", headers=hm)).status_code == 404  # публічне бачить лише автор і Голова
    assert "Публічне" not in (await client.get("/meetings", headers=hm)).text and "Командне" in (await client.get("/meetings", headers=hm)).text
    assert (await client.post(f"/meetings/{team}/delete", headers=hm)).status_code == 403
    token = await token_of(db)
    async with anon() as c:
        await c.post(f"/m/{token}/respond", data={"name": "Гість", "slot": ["0"]})
    assert "msg=meeting_deleted" in (await client.post(f"/meetings/{pub}/delete", headers=ha)).headers["location"]
    assert (await db.execute(select(func.count()).select_from(MeetingResponse))).scalar_one() == 0  # відповіді видалено каскадом
    async with anon() as c:
        assert (await c.get(f"/m/{token}")).status_code == 404


# ---------------- публічні опитування ----------------
async def test_public_poll_works_without_login_and_cookie_controls_editing(client, seed, db):
    org = await seed.org()
    ho = await seed.web_headers(await seed.user(org, role="owner"))
    await make_meeting(client, ho, kind="public", title="Для всіх")
    token = await token_of(db)
    assert len(token) >= 16
    async with anon() as c:
        page = await c.get(f"/m/{token}")
        assert page.status_code == 200 and "Для всіх" in page.text and 'name="name"' in page.text
        assert page.headers["cache-control"] == "no-store" and "csrf_token" not in page.text and "Вийти" not in page.text
        r = await c.post(f"/m/{token}/respond", data={"name": "Гість <b>1</b>", "slot": ["0", "1"]})
    assert r.status_code == 303 and "msg=meeting_saved" in r.headers["location"]
    raw = r.headers["set-cookie"]
    assert "HttpOnly" in raw and f"Path=/m/{token}" in raw and "samesite=lax" in raw.lower()
    cookie = {"Cookie": raw.split(";")[0]}

    async with anon() as c:  # інша людина з тим самим іменем (в іншому регістрі) не може перезаписати чужу відповідь
        clash = await c.post(f"/m/{token}/respond", data={"name": "ГІСТЬ <B>1</B>", "slot": ["5"]})
        assert clash.status_code == 409 and "вже зайняте" in clash.text and "set-cookie" not in clash.headers
        forged = await c.post(f"/m/{token}/respond", data={"name": "Гість <b>1</b>", "slot": ["5"]},
                              headers={"Cookie": f"oms_m_{(await db.execute(select(Meeting.id))).scalar_one().hex[:16]}={uuid.uuid4()}.bad"})
        assert forged.status_code == 409
        mine = await c.get(f"/m/{token}", headers=cookie)
        assert "Гість &lt;b&gt;1&lt;/b&gt;" in mine.text and "<b>1</b>" not in mine.text and "Ви вже відповіли" in mine.text
        edit = await c.post(f"/m/{token}/respond", data={"name": "Гість <b>1</b>", "slot": ["2"]}, headers=cookie)
        assert edit.status_code == 303 and "set-cookie" not in edit.headers
        rename = await c.post(f"/m/{token}/respond", data={"name": "Нове ім'я", "slot": ["2"]}, headers=cookie)
        assert rename.status_code == 303
        other = await c.post(f"/m/{token}/respond", data={"name": "Інший", "slot": ["2", "3"]})
        assert other.status_code == 303 and "set-cookie" in other.headers
    rows = (await db.execute(select(MeetingResponse.name, MeetingResponse.slots).order_by(MeetingResponse.created_at))).all()
    assert [(r.name, r.slots) for r in rows] == [("Нове ім'я", [2]), ("Інший", [2, 3])]


async def test_public_poll_validation_closed_and_errors_keep_input(client, seed, db):
    org = await seed.org()
    ho = await seed.web_headers(await seed.user(org, role="owner"))
    mid = await make_meeting(client, ho, kind="public")
    token = await token_of(db)
    async with anon() as c:
        bad = await c.post(f"/m/{token}/respond", data={"name": "Іра", "slot": ["99"]})
        assert bad.status_code == 400 and "Некоректний вибір" in bad.text and 'value="Іра"' in bad.text
        kept = await c.post(f"/m/{token}/respond", data={"name": "Іра", "slot": ["99", "1"]})
        assert 'name="slot" value="1"' in kept.text and "checked" in kept.text  # вибір не губиться при помилці
        assert (await c.post(f"/m/{token}/respond", data={"name": "  ", "slot": ["1"]})).status_code == 400
        assert (await c.post(f"/m/{token}/respond", data={"name": "x" * 61, "slot": ["1"]})).status_code == 400
        assert (await c.post(f"/m/{token}/respond", data={"name": "Без слотів"})).status_code == 303  # порожня відповідь допустима
        assert (await c.get("/m/unknown-token")).status_code == 404
    await client.post(f"/meetings/{mid}/finalize", data={"start": "0", "length": "2"}, headers=ho)
    async with anon() as c:
        page = await c.get(f"/m/{token}")
        assert "Обрано час" in page.text and "Зберегти відповідь" not in page.text
        closed = await c.post(f"/m/{token}/respond", data={"name": "Пізно", "slot": ["1"]})
        assert closed.status_code == 409 and "закрите" in closed.text
    assert (await db.execute(select(func.count()).select_from(MeetingResponse))).scalar_one() == 1
    assert (await db.execute(select(func.count()).select_from(AuditLog).where(AuditLog.action == "meeting.finalized"))).scalar_one() == 1


async def test_team_meeting_is_not_reachable_through_public_route(client, seed, db):
    org = await seed.org()
    ho = await seed.web_headers(await seed.user(org, role="owner"))
    mid = await make_meeting(client, ho)
    assert (await db.execute(select(Meeting.token))).scalar_one() is None
    async with anon() as c:
        assert (await c.get(f"/m/{mid}")).status_code == 404
        assert (await c.post(f"/m/{mid}/respond", data={"name": "х", "slot": ["0"]})).status_code == 404
        assert (await c.get(f"/meetings/{mid}")).status_code == 303  # без входу — на сторінку входу


async def test_public_results_hidden_when_author_disabled_them(client, seed, db):
    org = await seed.org()
    ho = await seed.web_headers(await seed.user(org, role="owner"))
    mid = await make_meeting(client, ho, kind="public", show_results=None)
    token = await token_of(db)
    async with anon() as c:
        r1 = await c.post(f"/m/{token}/respond", data={"name": "Перший", "slot": ["0"]})
        await c.post(f"/m/{token}/respond", data={"name": "Другий", "slot": ["0"]})
        page = await c.get(f"/m/{token}", headers={"Cookie": r1.headers["set-cookie"].split(";")[0]})
    assert "Другий" not in page.text and "не показує загальний результат" in page.text and "slot-data" in page.text
    assert '"names":[]' in page.text.split('id="slot-data">')[1].split("</script>")[0]
    owner_page = (await client.get(f"/meetings/{mid}", headers=ho)).text
    assert "Другий" in owner_page and "Перший" in owner_page  # автор бачить усе


async def test_public_limits_rate_capacity_and_open_polls(client, seed, db, monkeypatch):
    org = await seed.org()
    ho = await seed.web_headers(await seed.user(org, role="owner"))
    await make_meeting(client, ho, kind="public")
    token = await token_of(db)
    monkeypatch.setattr("app.modules.meetings.rules.MAX_RESPONSES", 1)
    async with anon() as c:
        assert (await c.post(f"/m/{token}/respond", data={"name": "Один", "slot": ["0"]})).status_code == 303
        full = await c.post(f"/m/{token}/respond", data={"name": "Два", "slot": ["0"]})
        assert full.status_code == 409 and "ліміту" in full.text
    monkeypatch.setattr("app.web.routes_public_meetings._limiter", RateLimiter(limit=1, window_seconds=60))
    async with anon() as c:
        await c.post(f"/m/{token}/respond", data={"name": "Три", "slot": ["0"]})
        limited = await c.post(f"/m/{token}/respond", data={"name": "Чотири", "slot": ["0"]})
        assert "err=too_many_requests" in limited.headers["location"]
    monkeypatch.setattr("app.modules.meetings.service.MAX_OPEN_PUBLIC", 1)
    r = await client.post("/meetings", data={"title": "Ще одне", "kind": "public", "date_from": future(3), "start_hour": "9", "end_hour": "12", "step": "60"}, headers=ho)
    assert r.status_code == 400 and "Забагато відкритих" in r.text


# ---------------- Telegram: публічне опитування без введення імені ----------------
BOT = "123456:TEST-TOKEN"


def init_data(user, token=BOT, age=0, tamper=None):
    """Підпис initData за специфікацією Telegram (незалежно від коду застосунку)."""
    import hashlib
    import hmac
    import json
    import time
    from urllib.parse import urlencode
    fields = {"auth_date": str(int(time.time()) - age), "user": json.dumps(user, ensure_ascii=False, separators=(",", ":")), "query_id": "AAH"}
    check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    fields["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    fields.update(tamper or {})
    return urlencode(fields)


async def test_public_poll_uses_verified_telegram_identity(client, seed, db, monkeypatch):
    from app.core.config import get_settings
    monkeypatch.setattr(get_settings(), "telegram_bot_token", BOT)
    org = await seed.org()
    ho = await seed.web_headers(await seed.user(org, role="owner"))
    await make_meeting(client, ho, kind="public")
    token = await token_of(db)
    ivan = {"id": 42, "first_name": "Іван", "last_name": "Петренко", "username": "ivan_p"}

    async with anon() as c:
        who = await c.post(f"/m/{token}/tg", json={"init_data": init_data(ivan)})
        assert who.json() == {"verified": True, "name": "Іван Петренко", "slots": [], "answered": False}
        r = await c.post(f"/m/{token}/respond", data={"name": "Підроблене ім'я", "slot": ["0", "1"], "tg_init_data": init_data(ivan)})
        assert r.status_code == 303 and "set-cookie" not in r.headers  # cookie не потрібна: ідентичність це Telegram ID
    row = (await db.execute(select(MeetingResponse))).scalar_one()
    assert (row.name, row.name_key, row.slots, row.secret_hash) == ("Іван Петренко", "tg:42", [0, 1], None)

    async with anon() as other_device:  # інший пристрій без cookie: та сама людина змінює свою відповідь
        again = await other_device.post(f"/m/{token}/tg", json={"init_data": init_data(ivan)})
        assert again.json()["answered"] is True and again.json()["slots"] == [0, 1]
        await other_device.post(f"/m/{token}/respond", data={"slot": ["2"], "tg_init_data": init_data(ivan)})
        masha = await other_device.post(f"/m/{token}/respond", data={"slot": ["2"], "tg_init_data": init_data({"id": 43, "first_name": "Марія"})})
        assert masha.status_code == 303
    db.expire_all()
    rows = (await db.execute(select(MeetingResponse.name, MeetingResponse.slots).order_by(MeetingResponse.created_at))).all()
    assert [(r.name, r.slots) for r in rows] == [("Іван Петренко", [2]), ("Марія", [2])]

    async with anon() as c:  # хтось уручну вводить ім'я, яке вже належить людині з Telegram: це підміна
        fake = await c.post(f"/m/{token}/respond", data={"name": "іван петренко", "slot": ["0"]})
        assert fake.status_code == 409 and "вже зайняте" in fake.text


async def test_public_telegram_data_is_ignored_unless_signature_is_valid(client, seed, db, monkeypatch):
    from app.core.config import get_settings
    org = await seed.org()
    ho = await seed.web_headers(await seed.user(org, role="owner"))
    await make_meeting(client, ho, kind="public")
    token = await token_of(db)
    ivan = {"id": 42, "first_name": "Іван", "last_name": "Петренко"}
    monkeypatch.setattr(get_settings(), "telegram_bot_token", BOT)
    bad_variants = [init_data(ivan, token="999:OTHER"), init_data(ivan, age=3 * 24 * 3600),
                    init_data(ivan, tamper={"user": '{"id":1,"first_name":"Хтось"}'}), "garbage", ""]
    async with anon() as c:
        for bad in bad_variants:
            assert (await c.post(f"/m/{token}/tg", json={"init_data": bad})).json() == {"verified": False}
        r = await c.post(f"/m/{token}/respond", data={"name": "Звичайний гість", "slot": ["0"], "tg_init_data": bad_variants[2]})
        assert r.status_code == 303 and "set-cookie" in r.headers  # підпис недійсний: звичайна анонімна відповідь за введеним іменем
    assert (await db.execute(select(MeetingResponse.name, MeetingResponse.name_key))).one() == ("Звичайний гість", "n:звичайний гість")
    monkeypatch.setattr(get_settings(), "telegram_bot_token", "")  # токен бота не налаштовано: Telegram-вхід вимкнено
    async with anon() as c:
        assert (await c.post(f"/m/{token}/tg", json={"init_data": init_data(ivan)})).json() == {"verified": False}
        none = await c.post(f"/m/{token}/respond", data={"name": "Інший", "slot": ["0"], "tg_init_data": init_data(ivan)})
        assert none.status_code == 303
    assert sorted((await db.execute(select(MeetingResponse.name_key))).scalars()) == ["n:звичайний гість", "n:інший"]
    assert (await anon().post("/m/unknown/tg", json={"init_data": "x"})).status_code == 404


# ---------------- свій крок, цілодобово, день одним слотом ----------------
async def test_custom_step_all_day_and_whole_day_mode(client, seed, db):
    org = await seed.org()
    ho = await seed.web_headers(await seed.user(org, role="owner"))
    await make_meeting(client, ho, title="Свій крок", end_hour="18", step="custom", step_custom="45")
    await make_meeting(client, ho, title="Цілодобово", all_day="1", start_hour="9", end_hour="10", step="60")
    got = {m.title: (m.start_minute, m.end_minute, m.step_minutes) for m in (await db.execute(select(Meeting))).scalars()}
    assert got["Свій крок"] == (540, 1080, 45) and got["Цілодобово"] == (0, 1440, 60)

    mid = await make_meeting(client, ho, title="Вибір днів", kind="public", step="1440", start_hour="10", end_hour="11")
    assert (await db.execute(select(Meeting.start_minute, Meeting.end_minute, Meeting.step_minutes).where(Meeting.id == mid))).one() == (0, 1440, 1440)
    token = (await db.execute(select(Meeting.token).where(Meeting.id == mid))).scalar_one()
    async with anon() as c:
        page = await c.get(f"/m/{token}")
        assert "Проведіть по днях" in page.text and page.text.count('name="slot"') == 2  # два дні, по одній клітинці
        assert "Весь день" in page.text and "data-draw-toggle" in page.text
        assert (await c.post(f"/m/{token}/respond", data={"name": "Іра", "slot": ["0", "1"]})).status_code == 303
        assert (await c.post(f"/m/{token}/respond", data={"name": "Оля", "slot": ["2"]})).status_code == 400  # за межами сітки
        assert "вікно: весь день" in (await c.get(f"/m/{token}")).text
    assert "err=slots_invalid" in (await client.post(f"/meetings/{mid}/finalize", data={"start": "1", "length": "2"}, headers=ho)).headers["location"]
    assert "msg=meeting_finalized" in (await client.post(f"/meetings/{mid}/finalize", data={"start": "1", "length": "1"}, headers=ho)).headers["location"]


async def test_grid_size_is_limited(client, seed, db):
    org = await seed.org()
    ho = await seed.web_headers(await seed.user(org, role="owner"))
    r = await client.post("/meetings", data={"title": "Завелика", "date_from": future(1), "date_to": future(31), "all_day": "1", "step": "15"}, headers=ho)
    assert r.status_code == 400 and "Забагато клітинок" in r.text
    ok = await client.post("/meetings", data={"title": "Нормальна", "date_from": future(1), "date_to": future(31), "all_day": "1", "step": "60"}, headers=ho)
    assert ok.status_code == 303
