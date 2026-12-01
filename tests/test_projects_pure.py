import datetime as dt
import uuid

import pytest

from app.modules.permissions import policy as p
from app.modules.permissions.policy import Actor, ProjectAccess
from app.modules.projects import rules as pr
from app.modules.tasks import rules as tr

ORG, D1, D2 = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()


def ctx(**kw):
    base = dict(status="created", is_subtask=False, requires_report=False, my_assignment=None, has_assignments=False,
                has_children=False, open_children=0, can_manage=False, can_confirm=False)
    base.update(kw)
    return tr.TaskCtx(**base)


def targets(c):
    return {k: v["action"] for k, v in pr.moves_for(c).items()}


# ---- переміщення карток ----
def test_assignee_moves_through_the_flow():
    pending = ctx(status="pending_acceptance", my_assignment="pending", has_assignments=True)
    assert targets(pending) == {"in_progress": "accept"}
    working = ctx(status="in_progress", my_assignment="accepted", has_assignments=True)
    assert targets(working) == {"needs_help": "need_help", "in_review": "submit"}
    helping = ctx(status="needs_help", my_assignment="accepted", has_assignments=True)
    assert targets(helping) == {"in_progress": "resume", "in_review": "submit"}


def test_manager_and_confirmer_moves():
    start = ctx(can_manage=True)
    assert targets(start) == {"in_progress": "start", "cancelled": "cancel"}
    review = ctx(status="in_review", has_assignments=True, can_manage=True, can_confirm=True)
    assert targets(review) == {"done": "approve", "in_progress": "reject", "cancelled": "cancel"}
    container = ctx(status="in_progress", has_children=True, can_confirm=True, can_manage=True)
    assert targets(container) == {"needs_help": "need_help", "done": "approve", "cancelled": "cancel"}  # керівник теж може позначити «потрібна допомога»
    done = ctx(status="done", can_confirm=True)
    assert targets(done) == {"in_progress": "reopen"}
    cancelled = ctx(status="cancelled", can_confirm=True)
    assert targets(cancelled) == {"created": "reopen"}


def test_sole_confirming_assignee_can_jump_to_done_and_outsiders_cannot_move():
    me = ctx(status="in_progress", my_assignment="accepted", has_assignments=True, sole_assignee=True, can_confirm=True)
    assert targets(me)["done"] == "submit"
    assert pr.moves_for(ctx(status="in_progress", has_assignments=True)) == {}  # сторонній ні на що не впливає
    assert pr.moves_for(ctx(status="done")) == {}


def test_note_modes_follow_task_rules():
    working = ctx(status="in_progress", my_assignment="accepted", has_assignments=True, requires_report=True, can_manage=True)
    m = pr.moves_for(working)
    assert m["needs_help"]["note"] == "required" and m["in_review"]["note"] == "required" and m["cancelled"]["note"] == "optional"
    no_report = ctx(status="in_progress", my_assignment="accepted", has_assignments=True)
    assert pr.moves_for(no_report)["in_review"]["note"] == "none"
    assert pr.moves_for(ctx(status="needs_help", my_assignment="accepted", has_assignments=True))["in_progress"]["note"] == "optional"
    assert pr.moves_for(ctx(status="in_review", can_confirm=True, has_assignments=True))["in_progress"]["note"] == "required"


@pytest.mark.parametrize("status", tr.STATUSES)
def test_every_offered_move_is_really_allowed_by_task_rules(status):
    for flags in ({}, {"can_manage": True}, {"can_confirm": True}, {"my_assignment": "pending", "has_assignments": True},
                  {"my_assignment": "accepted", "has_assignments": True, "sole_assignee": True, "can_confirm": True, "can_manage": True}):
        c = ctx(status=status, **flags)
        for to, mv in pr.moves_for(c).items():
            assert tr.check_action(c, mv["action"], "x") is None  # підказка інтерфейсу ніколи не суперечить правилам
            assert tr.next_status(c, mv["action"]) == to != status


def test_decline_is_never_a_board_move():
    assert "decline" not in pr.MOVE_ACTIONS


# ---- стан проєкту ----
TODAY = dt.date(2026, 12, 10)


def health(**kw):
    base = dict(status="active", total=10, done=2, open_=8, overdue=0, help_=0, deadline=None, today=TODAY)
    base.update(kw)
    return pr.health(**base)


def test_health_levels():
    assert health() == "ok"
    assert health(overdue=1) == "risk" and health(help_=1) == "risk"
    assert health(deadline=TODAY - dt.timedelta(days=1)) == "late"
    assert health(deadline=TODAY - dt.timedelta(days=1), open_=0) == "ok"  # усе закрито, прострочувати нема чого
    assert health(deadline=TODAY + dt.timedelta(days=2), done=2) == "risk"  # скоро, а готово менше 80%
    assert health(deadline=TODAY + dt.timedelta(days=2), done=9, total=10) == "ok"
    assert health(deadline=TODAY + dt.timedelta(days=30)) == "ok"
    assert health(deadline=TODAY + dt.timedelta(days=2), open_=0, done=2) == "ok"  # відкритих завдань немає
    assert health(status="completed", overdue=5) == "done" and health(status="archived") == "archived"
    assert health(total=0, done=0, open_=0, deadline=TODAY + dt.timedelta(days=1)) == "ok"


def test_palette_and_labels_are_complete():
    assert pr.DEFAULT_COLOR in pr.COLORS and len(pr.COLORS) == 8
    assert set(pr.STATUS_LABELS) == set(pr.STATUSES) and set(pr.HEALTH_LABELS) == set(pr.HEALTH_CLASS)
    assert set(pr.BOARD_COLUMNS) | {"cancelled"} == set(tr.STATUSES)


def test_template_deadlines():
    now = dt.datetime(2026, 12, 1, 12, 0, tzinfo=dt.timezone.utc)
    deadline = dt.date(2026, 12, 25)
    d = pr.template_deadline(deadline, 21, "Europe/Kyiv", now)
    assert d == dt.datetime(2026, 12, 4, 16, 0, tzinfo=dt.timezone.utc)  # 18:00 за Києвом (зима, UTC+2)
    assert pr.template_deadline(deadline, 0, "Europe/Kyiv", now).date() == deadline
    assert pr.template_deadline(deadline, -3, "Europe/Kyiv", now).date() == dt.date(2026, 12, 28)  # після заходу
    assert pr.template_deadline(dt.date(2026, 12, 3), 21, "Europe/Kyiv", now) is None  # минула дата не призначається
    assert pr.template_deadline(None, 5, "Europe/Kyiv", now) is None
    assert [t for t, _ in pr.TEMPLATES["event"][1]][0] == "Узгодити дату й формат" and pr.TEMPLATES["empty"][1] == ()


# ---- права ----
def actor(role="member", dept=None, uid=None):
    return Actor(user_id=uid or uuid.uuid4(), org_id=ORG, is_owner=role == "owner", department_id=dept, is_dept_head=role == "head")


def test_project_permissions():
    creator, lead, participant = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    proj = ProjectAccess(created_by=creator, lead_id=lead, department_id=D1)
    assert p.can_manage_project(actor("owner"), proj) and p.can_manage_project(actor(uid=creator), proj)
    assert p.can_manage_project(actor(uid=lead), proj) and p.can_manage_project(actor("head", D1), proj)
    assert not p.can_manage_project(actor("head", D2), proj) and not p.can_manage_project(actor(uid=participant), proj)
    assert not p.can_manage_project(actor("member", D1), proj)  # звичайний учасник відділу не керує
    assert not p.can_view_project(actor(uid=participant), proj)
    seen = ProjectAccess(created_by=creator, lead_id=lead, department_id=D1, is_participant=True)
    assert p.can_view_project(actor(uid=participant), seen) and not p.can_manage_project(actor(uid=participant), seen)
    nodept = ProjectAccess(created_by=creator, lead_id=None, department_id=None)
    assert not p.can_manage_project(actor("head", D1), nodept)  # проєкт без відділу керує лише Голова організації


def test_project_creation_and_department_rules():
    assert p.can_create_project(actor("owner")) and p.can_create_project(actor("head", D1)) and not p.can_create_project(actor("member", D1))
    assert p.can_set_project_department(actor("owner"), None) and p.can_set_project_department(actor("owner"), D2)
    assert p.can_set_project_department(actor("head", D1), D1)
    assert not p.can_set_project_department(actor("head", D1), D2) and not p.can_set_project_department(actor("head", D1), None)
