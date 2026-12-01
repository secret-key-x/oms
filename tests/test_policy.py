import uuid

from app.modules.permissions import policy as p
from app.modules.permissions.policy import Actor

ORG = uuid.uuid4()
D1, D2 = uuid.uuid4(), uuid.uuid4()


def actor(role="member", dept=None):
    return Actor(user_id=uuid.uuid4(), org_id=ORG, is_owner=role == "owner",
                 department_id=dept, is_dept_head=role == "head")


def test_only_owner_manages_structure():
    for fn in (p.can_create_department, p.can_delete_department, p.can_assign_head,
               p.can_manage_members, p.can_manage_api_keys):
        assert fn(actor("owner"))
        assert not fn(actor("head", D1))
        assert not fn(actor("member", D1))


def test_view_department():
    assert p.can_view_department(actor("owner"), D1) and p.can_view_department(actor("owner"), D2)
    assert p.can_view_department(actor("head", D1), D1)
    assert not p.can_view_department(actor("head", D1), D2)
    assert p.can_view_department(actor("member", D1), D1)
    assert not p.can_view_department(actor("member", None), D1)


def test_view_member():
    me = actor("member", D1)
    assert p.can_view_member(me, me.user_id, None)  # себе бачить завжди
    assert p.can_view_member(me, uuid.uuid4(), D1)
    assert not p.can_view_member(me, uuid.uuid4(), D2)
    assert not p.can_view_member(me, uuid.uuid4(), None)
    assert p.can_view_member(actor("owner"), uuid.uuid4(), D2)


def test_assign_task_rules():
    assert p.can_assign_task(actor("owner"), D2)
    assert p.can_assign_task(actor("owner"), None)
    head = actor("head", D1)
    assert p.can_assign_task(head, D1)
    assert not p.can_assign_task(head, D2)
    assert not p.can_assign_task(head, None)
    assert not p.can_assign_task(actor("member", D1), D1)


def test_head_without_department_cannot_assign():
    assert not p.can_assign_task(actor("head", None), None)


def test_create_task():
    assert p.can_create_task(actor("owner")) and p.can_create_task(actor("head", D1))
    assert not p.can_create_task(actor("member", D1))


def test_visible_scope():
    assert p.visible_department_scope(actor("owner")) is None
    assert p.visible_department_scope(actor("head", D1)) == D1
    assert p.visible_department_scope(actor("member", None)) is None  # без відділу: список фільтрується окремо за user_id
