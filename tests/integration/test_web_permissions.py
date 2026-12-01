from sqlalchemy import func, select

from app.models import DepartmentMembership


async def test_unauthenticated_redirects_to_login(client):
    r = await client.get("/departments")
    assert r.status_code == 303 and r.headers["location"] == "/login"


async def test_post_without_csrf_is_forbidden(client, seed):
    org = await seed.org()
    owner = await seed.user(org, role="owner")
    h = await seed.web_headers(owner)
    r = await client.post("/departments", data={"name": "ПР"}, headers={"Cookie": h["Cookie"]})
    assert r.status_code == 403
    ok = await client.post("/departments", data={"name": "ПР"}, headers=h)
    assert ok.status_code == 303 and "msg=department_created" in ok.headers["location"]


async def test_head_cannot_create_or_delete_departments(client, seed):
    org = await seed.org()
    d = await seed.dept(org, "Медіа")
    head = await seed.user(org, "Г", "Л", dept=d, head=True)
    h = await seed.web_headers(head)
    assert (await client.post("/departments", data={"name": "Новий"}, headers=h)).status_code == 403
    assert (await client.post(f"/departments/{d.id}/delete", headers=h)).status_code == 403
    assert (await client.post(f"/departments/{d.id}/head", data={"user_id": ""}, headers=h)).status_code == 403
    assert (await client.post("/members", data={"first_name": "А", "last_name": "Б"}, headers=h)).status_code == 403


async def test_head_sees_only_own_department(client, seed):
    org = await seed.org()
    d1, d2 = await seed.dept(org, "Медіа"), await seed.dept(org, "Організаційний")
    head = await seed.user(org, "Г", "Л", dept=d1, head=True)
    await seed.user(org, "Свій", "Колега", dept=d1)
    await seed.user(org, "Чужий", "Учасник", dept=d2)
    h = await seed.web_headers(head)
    assert (await client.get(f"/departments/{d1.id}", headers=h)).status_code == 200
    assert (await client.get(f"/departments/{d2.id}", headers=h)).status_code == 404
    page = (await client.get("/members", headers=h)).text
    assert "Колега" in page and "Учасник" not in page
    deps = (await client.get("/departments", headers=h)).text
    assert "Медіа" in deps and "Організаційний" not in deps


async def test_member_without_department_sees_only_self(client, seed):
    org = await seed.org()
    d = await seed.dept(org, "Медіа")
    await seed.user(org, "Хтось", "Інший", dept=d)
    me = await seed.user(org, "Я", "Сам")
    page = (await client.get("/members", headers=await seed.web_headers(me))).text
    assert "Сам" in page and "Інший" not in page


async def test_one_main_department_transfer_moves_person(client, seed, db):
    org = await seed.org()
    owner = await seed.user(org, role="owner")
    d1, d2 = await seed.dept(org, "А"), await seed.dept(org, "Б")
    u = await seed.user(org, "П", "Р", dept=d1, head=True)
    h = await seed.web_headers(owner)
    r = await client.post(f"/members/{u.id}/transfer", data={"department_id": str(d2.id)}, headers=h)
    assert r.status_code == 303
    db.expire_all()
    rows = (await db.execute(select(DepartmentMembership).where(DepartmentMembership.user_id == u.id))).scalars().all()
    assert len(rows) == 1 and rows[0].department_id == d2.id and rows[0].is_head is False


async def test_head_assignment_replaces_previous_head(client, seed, db):
    org = await seed.org()
    owner = await seed.user(org, role="owner")
    d = await seed.dept(org, "А")
    u1 = await seed.user(org, "Один", "Перший", dept=d, head=True)
    u2 = await seed.user(org, "Два", "Другий", dept=d)
    outsider = await seed.user(org, "Зовнішній", "Без")
    h = await seed.web_headers(owner)
    assert "err=head_must_be_member" in (await client.post(f"/departments/{d.id}/head", data={"user_id": str(outsider.id)}, headers=h)).headers["location"]
    assert "msg=head_set" in (await client.post(f"/departments/{d.id}/head", data={"user_id": str(u2.id)}, headers=h)).headers["location"]
    heads = (await db.execute(select(func.count()).select_from(DepartmentMembership).where(
        DepartmentMembership.department_id == d.id, DepartmentMembership.is_head.is_(True)))).scalar_one()
    assert heads == 1
    new_head = (await db.execute(select(DepartmentMembership.user_id).where(
        DepartmentMembership.department_id == d.id, DepartmentMembership.is_head.is_(True)))).scalar_one()
    assert new_head == u2.id and new_head != u1.id


async def test_delete_department_blocked_until_empty(client, seed):
    org = await seed.org()
    owner = await seed.user(org, role="owner")
    d = await seed.dept(org, "А")
    await seed.user(org, "Про", "Стий", dept=d)
    await seed.user(org, "Го", "Лова", dept=d, head=True)
    h = await seed.web_headers(owner)
    r = await client.post(f"/departments/{d.id}/delete", headers=h)
    assert "err=department_not_empty" in r.headers["location"]
    await client.post(f"/members/{(await _first_non_head(client, h, d, seed)).id}/transfer", data={"department_id": ""}, headers=h)
    r = await client.post(f"/departments/{d.id}/delete", headers=h)  # лишилась лише голова
    assert "msg=department_deleted" in r.headers["location"]


async def _first_non_head(client, h, d, seed):
    from sqlalchemy import select
    from app.models import User
    uid = (await seed.db.execute(select(DepartmentMembership.user_id).where(
        DepartmentMembership.department_id == d.id, DepartmentMembership.is_head.is_(False)))).scalar_one()
    return (await seed.db.execute(select(User).where(User.id == uid))).scalar_one()


async def test_password_login_for_owner_only(client, seed):
    org = await seed.org()
    await seed.user(org, role="owner", email="boss@example.com", password="long-enough-password")
    await seed.user(org, "Ю", "Зер", email="user@example.com", password="long-enough-password")
    cookie = {"Cookie": "oms_login_csrf=t"}
    ok = await client.post("/login/password", data={"email": "Boss@Example.com", "password": "long-enough-password", "login_csrf": "t"}, headers=cookie)
    assert ok.status_code == 303 and ok.headers["location"] == "/"
    wrong = await client.post("/login/password", data={"email": "boss@example.com", "password": "nope", "login_csrf": "t"}, headers=cookie)
    assert "err=credentials_invalid" in wrong.headers["location"]
    member = await client.post("/login/password", data={"email": "user@example.com", "password": "long-enough-password", "login_csrf": "t"}, headers=cookie)
    assert "err=credentials_invalid" in member.headers["location"]
