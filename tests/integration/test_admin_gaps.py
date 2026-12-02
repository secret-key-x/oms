import datetime as dt

from sqlalchemy import func, select

from app.models import AuditLog, Department, User, WebSession

PW = "long-enough-password"
NEW_PW = "another-long-password"


async def test_owner_edits_member_and_head_cannot(client, seed, db):
    org = await seed.org()
    d = await seed.dept(org, "Медіа")
    owner = await seed.user(org, role="owner")
    head = await seed.user(org, "Г", "Голова", dept=d, head=True)
    m = await seed.user(org, "Стара", "Назва")
    ho = await seed.web_headers(owner)
    r = await client.post(f"/members/{m.id}/edit", data={"first_name": "Нове", "last_name": "Прізвище",
                                                         "group_name": "МТ-1", "birth_date": "30.06.2006"}, headers=ho)
    assert "msg=member_updated" in r.headers["location"]
    db.expire_all()
    u = (await db.execute(select(User).where(User.id == m.id))).scalar_one()
    assert (u.first_name, u.last_name, u.group_name, u.birth_date) == ("Нове", "Прізвище", "МТ-1", dt.date(2006, 6, 30))
    bad = await client.post(f"/members/{m.id}/edit", data={"first_name": "А", "last_name": "Б", "birth_date": "31.02.2006"}, headers=ho)
    assert "err=invalid_input" in bad.headers["location"]
    empty = await client.post(f"/members/{m.id}/edit", data={"first_name": "", "last_name": "Б"}, headers=ho)
    assert "err=name_required" in empty.headers["location"]
    cleared = await client.post(f"/members/{m.id}/edit", data={"first_name": "Нове", "last_name": "Прізвище"}, headers=ho)
    db.expire_all()
    assert "msg=member_updated" in cleared.headers["location"]
    assert (await db.execute(select(User.group_name, User.birth_date).where(User.id == m.id))).one() == (None, None)  # порожнє очищає
    assert (await client.post(f"/members/{m.id}/edit", data={"first_name": "х", "last_name": "у"}, headers=await seed.web_headers(head))).status_code == 403
    assert "member.updated" in (await db.execute(select(AuditLog.action))).scalars().all()


async def test_deactivate_member_from_site(client, seed, db):
    org = await seed.org()
    owner = await seed.user(org, role="owner")
    m = await seed.user(org, "М", "Звичайний")
    hm = await seed.web_headers(m)
    ho = await seed.web_headers(owner)
    assert (await client.post(f"/members/{m.id}/deactivate", headers=hm)).status_code == 403
    assert "err=cannot_deactivate_owner" in (await client.post(f"/members/{owner.id}/deactivate", headers=ho)).headers["location"]
    r = await client.post(f"/members/{m.id}/deactivate", data={"next": "/members?q=x"}, headers=ho)
    assert r.headers["location"].startswith("/members?q=x") and "msg=member_deactivated" in r.headers["location"]
    db.expire_all()
    assert (await db.execute(select(User.is_active).where(User.id == m.id))).scalar_one() is False
    assert (await client.get("/members", headers=hm)).status_code == 303  # сесію завершено
    assert "Звичайний" not in (await client.get("/members", headers=ho)).text
    assert "member.deactivated" in (await db.execute(select(AuditLog.action))).scalars().all()


async def test_edit_department(client, seed, db):
    org = await seed.org()
    d1, d2 = await seed.dept(org, "Медіа"), await seed.dept(org, "Організаційний")
    owner = await seed.user(org, role="owner")
    head = await seed.user(org, "Г", "Голова", dept=d1, head=True)
    ho = await seed.web_headers(owner)
    r = await client.post(f"/departments/{d1.id}/edit", data={"name": "  Медіа  і  PR ", "description": "Опис"}, headers=ho)
    assert "msg=department_updated" in r.headers["location"]
    db.expire_all()
    assert (await db.execute(select(Department.name, Department.description).where(Department.id == d1.id))).one() == ("Медіа і PR", "Опис")
    dup = await client.post(f"/departments/{d1.id}/edit", data={"name": "організаційний"}, headers=ho)
    assert "err=department_exists" in dup.headers["location"]
    same = await client.post(f"/departments/{d1.id}/edit", data={"name": "Медіа і PR", "description": "Опис"}, headers=ho)  # без змін
    assert "msg=department_updated" in same.headers["location"]
    assert "err=invalid_input" in (await client.post(f"/departments/{d1.id}/edit", data={"name": " "}, headers=ho)).headers["location"]
    assert (await client.post(f"/departments/{d1.id}/edit", data={"name": "Х"}, headers=await seed.web_headers(head))).status_code == 403
    count = (await db.execute(select(func.count()).select_from(AuditLog).where(AuditLog.action == "department.updated"))).scalar_one()
    assert count == 1


async def login(client, email, password):
    cookie = {"Cookie": "oms_login_csrf=t"}
    return await client.post("/login/password", data={"email": email, "password": password, "login_csrf": "t"}, headers=cookie)


async def test_owner_changes_password_and_email(client, seed, db):
    org = await seed.org()
    owner = await seed.user(org, role="owner", email="boss@example.com", password=PW)
    other_member = await seed.user(org, "М", "Звичайний", email="taken@example.com")
    here, elsewhere = await seed.web_headers(owner), await seed.web_headers(owner)
    url = "/settings/account"

    assert "err=credentials_invalid" in (await client.post(url, data={"current_password": "wrong", "new_password": NEW_PW}, headers=here)).headers["location"]
    assert "err=password_weak" in (await client.post(url, data={"current_password": PW, "new_password": "short"}, headers=here)).headers["location"]
    assert "err=invalid_input" in (await client.post(url, data={"current_password": PW}, headers=here)).headers["location"]  # нічого не змінюється
    assert "err=invalid_input" in (await client.post(url, data={"current_password": PW, "email": "not-an-email"}, headers=here)).headers["location"]
    assert "err=email_taken" in (await client.post(url, data={"current_password": PW, "email": "TAKEN@example.com"}, headers=here)).headers["location"]
    assert (await client.get("/", headers=elsewhere)).status_code == 200  # невдалі спроби сесій не чіпають

    ok = await client.post(url, data={"current_password": PW, "new_password": NEW_PW, "email": "New@Example.com"}, headers=here)
    assert "msg=account_saved" in ok.headers["location"]
    assert (await client.get("/", headers=here)).status_code == 200  # поточна сесія лишається
    assert (await client.get("/", headers=elsewhere)).status_code == 303  # інші завершено
    assert "err=credentials_invalid" in (await login(client, "boss@example.com", PW)).headers["location"]
    assert "err=credentials_invalid" in (await login(client, "new@example.com", PW)).headers["location"]
    good = await login(client, "new@example.com", NEW_PW)
    assert good.status_code == 303 and good.headers["location"] == "/"
    entry = (await db.execute(select(AuditLog).where(AuditLog.action == "user.account_updated"))).scalar_one()
    assert entry.diff == {"fields": ["email", "password"]} and NEW_PW not in str(entry.diff)


async def test_account_form_is_owner_only_and_rate_limited(client, seed, db, monkeypatch):
    org = await seed.org()
    owner = await seed.user(org, role="owner", email="boss@example.com", password=PW)
    member = await seed.user(org, "М", "Звичайний")
    assert (await client.post("/settings/account", data={"current_password": PW, "new_password": NEW_PW}, headers=await seed.web_headers(member))).status_code == 403
    page = (await client.get("/settings", headers=await seed.web_headers(member))).text
    assert "Пошта й пароль Голови" not in page
    ho = await seed.web_headers(owner)
    assert "Пошта й пароль Голови" in (await client.get("/settings", headers=ho)).text

    from app.core.ratelimit import RateLimiter
    monkeypatch.setattr("app.web.routes_org._account_limiter", RateLimiter(limit=2, window_seconds=60))
    results = [(await client.post("/settings/account", data={"current_password": "bad", "new_password": NEW_PW}, headers=ho)).headers["location"]
               for _ in range(3)]
    assert "err=credentials_invalid" in results[0] and "err=too_many_requests" in results[2]
    assert (await db.execute(select(func.count()).select_from(WebSession))).scalar_one() >= 1
