import datetime as dt
import json
from zoneinfo import ZoneInfo

from sqlalchemy import update

from app.models import User
from tests.integration.test_tasks import act, new_task


async def test_owner_sees_department_progress_and_critical_problems(client, seed):
    org = await seed.org()
    owner = await seed.user(org, "Го", "Лова", role="owner")
    d = await seed.dept(org, "Медіа")
    w = await seed.user(org, "В", "Виконавець", dept=d)
    ho, hw = await seed.web_headers(owner), await seed.web_headers(w)
    tid = await new_task(client, ho, title="Термінова справа", priority="critical", department_id=str(d.id), assignee_ids=[str(w.id)])
    await act(client, hw, tid, "accept")
    await act(client, hw, tid, "need_help", "Потрібен ключ від зали")
    page = (await client.get("/", headers=ho)).text
    assert "Прогрес відділів" in page and "Медіа" in page and "Критичні проблеми" in page
    assert "Термінова справа" in page and "потрібна допомога: 1" in page


async def test_head_sees_only_own_department(client, seed):
    org = await seed.org()
    d1, d2 = await seed.dept(org, "Медіа"), await seed.dept(org, "Організаційний")
    head = await seed.user(org, "Г", "Л", dept=d1, head=True)
    owner = await seed.user(org, role="owner")
    await new_task(client, await seed.web_headers(owner), title="Чужа справа", department_id=str(d2.id))
    page = (await client.get("/", headers=await seed.web_headers(head))).text
    assert "Мій відділ: Медіа" in page
    assert "Організаційний" not in page and "Чужа справа" not in page and "Прогрес відділів" not in page


async def test_assignee_sees_pending_acceptance_until_answered(client, seed):
    org = await seed.org()
    owner, w = await seed.user(org, role="owner"), await seed.user(org, "В", "Виконавець")
    hw = await seed.web_headers(w)
    tid = await new_task(client, await seed.web_headers(owner), title="Підготувати анонс", assignee_ids=[str(w.id)])
    page = (await client.get("/", headers=hw)).text
    assert "Очікують вашої відповіді" in page and "Підготувати анонс" in page
    await act(client, hw, tid, "accept")
    assert "Очікують вашої відповіді" not in (await client.get("/", headers=hw)).text


async def test_birthdays_today_visible_only_to_owner(client, seed, db):
    org = await seed.org()
    owner, member = await seed.user(org, role="owner"), await seed.user(org, "Ім", "Іменинник")
    today = dt.datetime.now(ZoneInfo("Europe/Kyiv")).date()
    await db.execute(update(User).where(User.id == member.id).values(birth_date=dt.date(2000, today.month, today.day)))
    await db.commit()
    owner_page = (await client.get("/", headers=await seed.web_headers(owner))).text
    assert "Дні народження сьогодні" in owner_page and "Іменинник" in owner_page
    member_page = (await client.get("/", headers=await seed.web_headers(member))).text
    assert "Дні народження сьогодні" not in member_page


async def test_calendar_places_tasks_by_local_day_and_scope(client, seed):
    org, other = await seed.org(), await seed.org("other")
    owner, w, stranger = await seed.user(org, role="owner"), await seed.user(org, "В", "Виконавець"), await seed.user(org, "С", "Сторонній")
    ho = await seed.web_headers(owner)
    await new_task(client, ho, title="Кінець березня", deadline="2090-03-31T23:30", assignee_ids=[str(w.id)])
    await new_task(client, ho, title="Початок квітня", deadline="2090-04-01T00:30")  # за UTC це ще березень
    march = (await client.get("/calendar?month=2090-03&scope=managed", headers=ho)).text
    april = (await client.get("/calendar?month=2090-04&scope=managed", headers=ho)).text
    assert "Кінець березня" in march and "Початок квітня" not in march
    assert "Початок квітня" in april and "Кінець березня" not in april
    mine = (await client.get("/calendar?month=2090-03", headers=await seed.web_headers(w))).text
    assert "Кінець березня" in mine
    assert "Кінець березня" not in (await client.get("/calendar?month=2090-03", headers=await seed.web_headers(stranger))).text
    foreign = await seed.user(other, role="owner")
    assert "Кінець березня" not in (await client.get("/calendar?month=2090-03&scope=managed", headers=await seed.web_headers(foreign))).text


async def test_calendar_survives_garbage_parameters(client, seed):
    org = await seed.org()
    owner = await seed.user(org, role="owner")
    r = await client.get("/calendar?month=garbage&scope=zzz", headers=await seed.web_headers(owner))
    assert r.status_code == 200 and "Календар" in r.text


async def test_pwa_endpoints_are_public_and_correct(client):
    m = await client.get("/manifest.webmanifest")
    assert m.status_code == 200 and "application/manifest+json" in m.headers["content-type"]
    data = json.loads(m.text)
    assert data["start_url"] == "/" and data["display"] == "standalone" and data["lang"] == "uk"
    assert {i["sizes"] for i in data["icons"]} >= {"192x192", "512x512"}
    for icon in data["icons"]:
        assert (await client.get(icon["src"])).status_code == 200
    sw = await client.get("/sw.js")
    assert sw.status_code == 200 and "javascript" in sw.headers["content-type"]
    assert sw.headers["cache-control"] == "no-cache" and sw.headers["service-worker-allowed"] == "/"
    assert (await client.get("/offline")).status_code == 200
    login = await client.get("/login")
    assert "default-src 'self'" in login.headers["content-security-policy"]
