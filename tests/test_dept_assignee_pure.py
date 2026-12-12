import uuid

from app.modules.notifications import events
from app.modules.permissions import policy as p
from app.modules.permissions.policy import Actor, TaskAccess

D1, D2, D3 = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()


def actor(role="member", dept=None):
    return Actor(user_id=uuid.uuid4(), org_id=uuid.uuid4(), is_owner=role == "owner", department_id=dept, is_dept_head=role == "head")


def test_only_owner_can_pick_department():
    assert p.can_delegate_task(actor("owner"))
    assert not p.can_delegate_task(actor("head", D1)) and not p.can_delegate_task(actor("member", D1))


def test_delegated_head_manages_task_and_sees_parent():
    author = uuid.uuid4()
    t = TaskAccess(author_id=author, curator_id=None, department_id=D1, delegated_department_id=D2)
    assert p.can_manage_task(actor("head", D2), t) and p.can_view_task(actor("head", D2), t)
    assert not p.can_manage_task(actor("head", D3), t) and not p.can_manage_task(actor("member", D2), t)
    parent = TaskAccess(author_id=author, curator_id=None, department_id=D1, child_delegated_department_ids=frozenset({D2}))
    assert p.can_view_task(actor("head", D2), parent) and not p.can_manage_task(actor("head", D2), parent)
    assert not p.can_view_task(actor("head", D3), parent) and not p.can_view_task(actor("member", D2), parent)
    sub = TaskAccess(author_id=author, curator_id=None, department_id=D1,
                     parent=TaskAccess(author_id=author, curator_id=None, department_id=D1, delegated_department_id=D2))
    assert p.can_manage_task(actor("head", D2), sub)  # відділ, якому доручено головне, керує й підзавданнями


def test_department_assigned_event_has_label_and_text():
    assert "task.department_assigned" in events.EVENT_TYPES
    title, text = events.render_message("task.department_assigned", title="Анонс", deadline="01.12.2026 18:00")
    assert title and "«Анонс»" in text and "01.12.2026 18:00" in text and "Призначте виконавця" in text
