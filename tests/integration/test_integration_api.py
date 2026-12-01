import uuid

from tests.integration.conftest import bearer

API = "/api/integration/v1"


async def test_upsert_creates_and_normalizes(client, seed):
    key = await seed.api_key(await seed.org())
    r = await client.post(f"{API}/members", headers=bearer(key), json={
        "first_name": "Гордій", "last_name": "Дацюк", "telegram_username": "@Gordiy_1030",
        "birth_date": "30.06.2006", "group_name": "МТЕМ-11"})
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["telegram_username"] == "gordiy_1030"
    assert body["birth_date"] == "2006-06-30"
    assert body["telegram_status"] == "unlinked" and body["telegram_id"] is None


async def test_upsert_is_idempotent_by_telegram_id(client, seed):
    key = await seed.api_key(await seed.org())
    base = {"first_name": "А", "last_name": "Б", "telegram_id": 111}
    r1 = await client.post(f"{API}/members", headers=bearer(key), json=base)
    r2 = await client.post(f"{API}/members", headers=bearer(key), json={**base, "group_name": "X-1"})
    assert (r1.status_code, r2.status_code) == (201, 200)
    assert r1.json()["id"] == r2.json()["id"]
    assert r2.json()["group_name"] == "X-1" and r2.json()["telegram_status"] == "confirmed"
    total = (await client.get(f"{API}/members", headers=bearer(key))).json()["total"]
    assert total == 1


async def test_username_only_then_telegram_id_is_same_person(client, seed):
    key = await seed.api_key(await seed.org())
    r1 = await client.post(f"{API}/members", headers=bearer(key),
                           json={"first_name": "А", "last_name": "Б", "telegram_username": "user_one"})
    r2 = await client.post(f"{API}/members", headers=bearer(key),
                           json={"first_name": "А", "last_name": "Б", "telegram_username": "@User_One", "telegram_id": 5})
    assert r1.json()["id"] == r2.json()["id"] and r2.json()["telegram_status"] == "confirmed"


async def test_telegram_id_conflict_is_409(client, seed):
    key = await seed.api_key(await seed.org())
    await client.post(f"{API}/members", headers=bearer(key),
                      json={"first_name": "А", "last_name": "Б", "telegram_id": 7, "external_id": "a"})
    r = await client.post(f"{API}/members", headers=bearer(key),
                          json={"first_name": "В", "last_name": "Г", "external_id": "b"})
    assert r.status_code == 201
    r = await client.patch(f"{API}/members/{r.json()['id']}", headers=bearer(key), json={"telegram_id": 7})
    assert r.status_code == 409 and r.json()["error"]["code"] == "telegram_id_taken"


async def test_bulk_reports_each_record(client, seed):
    key = await seed.api_key(await seed.org())
    r = await client.post(f"{API}/members/bulk", headers=bearer(key), json={"members": [
        {"first_name": "А", "last_name": "Б", "telegram_id": 1},
        {"first_name": "А", "last_name": "Б", "telegram_id": 1, "group_name": "G"},
        {"first_name": "Без", "last_name": "Дати", "birth_date": "31.02.2006"},
        {"first_name": "В", "last_name": "Г", "unknown_field": 1},
    ]})
    assert r.status_code == 200
    assert r.json()["summary"] == {"created": 1, "updated": 1, "errors": 2}
    assert [x["status"] for x in r.json()["results"]] == ["created", "updated", "error", "error"]


async def test_idempotency_key_replays_and_rejects_changed_body(client, seed):
    key = await seed.api_key(await seed.org())
    h = {**bearer(key), "Idempotency-Key": "abc-1"}
    body = {"first_name": "А", "last_name": "Б"}  # без telegram_id та external_id повтор без ключа дав би дубль
    r1 = await client.post(f"{API}/members", headers=h, json=body)
    r2 = await client.post(f"{API}/members", headers=h, json=body)
    assert r1.status_code == 201 and r2.status_code == 201 and r1.json()["id"] == r2.json()["id"]
    r3 = await client.post(f"{API}/members", headers=h, json={**body, "group_name": "other"})
    assert r3.status_code == 422 and r3.json()["error"]["code"] == "idempotency_key_reused"
    assert (await client.get(f"{API}/members", headers=bearer(key))).json()["total"] == 1


async def test_scopes_and_revocation(client, seed, db):
    org = await seed.org()
    read_only = await seed.api_key(org, ["members:read"])
    r = await client.post(f"{API}/members", headers=bearer(read_only), json={"first_name": "А", "last_name": "Б"})
    assert r.status_code == 403 and r.json()["error"]["code"] == "scope_missing"
    assert (await client.get(f"{API}/members")).status_code == 401
    assert (await client.get(f"{API}/members", headers=bearer("oms_deadbeef_wrong"))).status_code == 401
    from sqlalchemy import update
    from app.models import ApiKey
    from app.models.base import utcnow
    await db.execute(update(ApiKey).values(revoked_at=utcnow()))
    await db.commit()
    assert (await client.get(f"{API}/members", headers=bearer(read_only))).status_code == 401


async def test_tenant_isolation(client, seed):
    a, b = await seed.org("a"), await seed.org("b")
    key_a, key_b = await seed.api_key(a), await seed.api_key(b)
    created = await client.post(f"{API}/members", headers=bearer(key_b),
                                json={"first_name": "Чужий", "last_name": "Учасник", "telegram_id": 99})
    mid = created.json()["id"]
    assert (await client.get(f"{API}/members/{mid}", headers=bearer(key_a))).status_code == 404
    assert (await client.patch(f"{API}/members/{mid}", headers=bearer(key_a), json={"group_name": "x"})).status_code == 404
    assert (await client.delete(f"{API}/members/{mid}", headers=bearer(key_a))).status_code == 404
    assert (await client.get(f"{API}/members", headers=bearer(key_a))).json()["total"] == 0
    # той самий telegram_id в іншій організації не конфліктує
    r = await client.post(f"{API}/members", headers=bearer(key_a), json={"first_name": "Свій", "last_name": "Х", "telegram_id": 99})
    assert r.status_code == 201


async def test_department_must_belong_to_same_org(client, seed):
    a, b = await seed.org("a"), await seed.org("b")
    dept_b = await seed.dept(b, "Чужий відділ")
    key_a = await seed.api_key(a)
    r = await client.post(f"{API}/members", headers=bearer(key_a),
                          json={"first_name": "А", "last_name": "Б", "department_id": str(dept_b.id)})
    assert r.status_code == 404 and r.json()["error"]["code"] == "department_not_found"


async def test_link_code_then_login_flow(client, seed):
    org = await seed.org()
    key = await seed.api_key(org)
    m = (await client.post(f"{API}/members", headers=bearer(key), json={"first_name": "А", "last_name": "Б"})).json()
    code = (await client.post(f"{API}/members/{m['id']}/link-code", headers=bearer(key))).json()["code"]

    bad = await client.post(f"{API}/links/confirm", headers=bearer(key), json={"code": "ZZZZ-ZZZZ", "telegram_id": 321})
    assert bad.status_code == 400
    ok = await client.post(f"{API}/links/confirm", headers=bearer(key),
                           json={"code": code.lower(), "telegram_id": 321, "telegram_username": "@abc_def"})
    assert ok.status_code == 200 and ok.json()["telegram_status"] == "confirmed"
    reuse = await client.post(f"{API}/links/confirm", headers=bearer(key), json={"code": code, "telegram_id": 321})
    assert reuse.status_code == 400  # код одноразовий

    login = (await client.post(f"{API}/login-codes", headers=bearer(key), json={"telegram_id": 321})).json()["code"]
    form = {"code": login, "login_csrf": "tok"}
    r = await client.post("/login/code", data=form, headers={"Cookie": "oms_login_csrf=tok"})
    assert r.status_code == 303 and r.headers["location"] == "/"
    session_cookie = r.headers["set-cookie"].split(";")[0]
    assert (await client.get("/", headers={"Cookie": session_cookie})).status_code == 200
    again = await client.post("/login/code", data=form, headers={"Cookie": "oms_login_csrf=tok"})
    assert again.status_code == 303 and "err=code_invalid" in again.headers["location"]
    no_csrf = await client.post("/login/code", data={"code": login, "login_csrf": "wrong"}, headers={"Cookie": "oms_login_csrf=tok"})
    assert "err=csrf" in no_csrf.headers["location"]


async def test_login_code_requires_confirmed_link(client, seed):
    key = await seed.api_key(await seed.org())
    r = await client.post(f"{API}/login-codes", headers=bearer(key), json={"telegram_id": 555})
    assert r.status_code == 404 and r.json()["error"]["code"] == "member_not_linked"


async def test_deactivate_ends_sessions_and_blocks_owner(client, seed):
    org = await seed.org()
    key = await seed.api_key(org)
    owner = await seed.user(org, role="owner")
    member = await seed.user(org, "М", "Д", tg_id=77)
    headers = await seed.web_headers(member)
    assert (await client.get("/members", headers=headers)).status_code == 200
    assert (await client.delete(f"{API}/members/{member.id}", headers=bearer(key))).status_code == 204
    assert (await client.get("/members", headers=headers)).status_code == 303  # сесія знищена
    r = await client.delete(f"{API}/members/{owner.id}", headers=bearer(key))
    assert r.status_code == 409 and r.json()["error"]["code"] == "cannot_deactivate_owner"
