import uuid

from app.modules.notifications import events
from app.modules.permissions import policy as p
from app.modules.permissions.policy import Actor


def actor(role="member"):
    return Actor(user_id=uuid.uuid4(), org_id=uuid.uuid4(), is_owner=role == "owner",
                 department_id=uuid.uuid4() if role == "head" else None, is_dept_head=role == "head")


def test_only_owner_can_delegate():
    assert p.can_delegate_task(actor("owner"))
    assert not p.can_delegate_task(actor("head")) and not p.can_delegate_task(actor("member"))


def test_department_assigned_event_has_label_and_text():
    assert "task.department_assigned" in events.EVENT_TYPES
    title, text = events.render_message("task.department_assigned", title="Анонс", deadline="01.12.2026 18:00")
    assert title and "«Анонс»" in text and "01.12.2026 18:00" in text and "Призначте виконавця" in text
