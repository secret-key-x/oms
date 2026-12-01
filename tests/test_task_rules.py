import datetime as dt
import uuid

from app.modules.permissions import policy as p
from app.modules.permissions.policy import Actor, TaskAccess
from app.modules.tasks import rules as r

ORG, D1, D2 = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()


def ctx(**kw):
    base = dict(status="created", is_subtask=False, requires_report=False, my_assignment=None,
                has_assignments=False, has_children=False, open_children=0, can_manage=False, can_confirm=False)
    base.update(kw)
    return r.TaskCtx(**base)


def test_accept_and_decline():
    c = ctx(status="pending_acceptance", my_assignment="pending", has_assignments=True)
    assert r.check_action(c, "accept", None) is None
    assert r.check_action(c, "decline", "") == "reason_required"
    assert r.check_action(c, "decline", "немає часу") is None
    assert r.next_status(c, "accept") == "in_progress"
    assert r.check_action(ctx(status="in_progress", my_assignment="accepted"), "accept", None) == "action_not_allowed"
    assert r.check_action(ctx(status="done", my_assignment="pending"), "accept", None) == "action_not_allowed"
    assert r.check_action(ctx(status="pending_acceptance"), "accept", None) == "action_not_allowed"  # не виконавець


def test_submit_requires_report_when_configured():
    c = ctx(status="in_progress", my_assignment="accepted", has_assignments=True, requires_report=True)
    assert r.check_action(c, "submit", " ") == "report_required"
    assert r.check_action(c, "submit", "Зроблено") is None
    assert r.next_status(c, "submit") == "in_review"


def test_subtask_submit_goes_straight_to_done():
    c = ctx(status="in_progress", my_assignment="accepted", has_assignments=True, is_subtask=True)
    assert r.next_status(c, "submit") == "done"
    assert r.check_action(ctx(status="in_review", is_subtask=True, can_confirm=True), "approve", None) == "action_not_allowed"


def test_cannot_submit_with_open_subtasks():
    c = ctx(status="in_progress", my_assignment="accepted", has_assignments=True, has_children=True, open_children=2)
    assert r.check_action(c, "submit", "x") == "subtasks_not_done"


def test_all_subtasks_done_does_not_auto_complete_but_curator_can_confirm():
    # контейнер без прямих виконавців: лише підтвердження куратором завершує завдання
    c = ctx(status="in_progress", has_children=True, open_children=0, can_confirm=True)
    assert r.check_action(c, "approve", None) is None
    assert r.next_status(c, "approve") == "done"
    assert r.check_action(ctx(status="in_progress", has_children=True, can_confirm=False), "approve", None) == "action_not_allowed"
    assert r.check_action(ctx(status="in_progress", has_children=True, open_children=1, can_confirm=True), "approve", None) == "subtasks_not_done"


def test_approve_and_reject_only_for_confirmer_in_review():
    c = ctx(status="in_review", has_assignments=True, can_confirm=True)
    assert r.check_action(c, "approve", None) is None
    assert r.check_action(c, "reject", None) == "reason_required"
    assert r.check_action(c, "reject", "переробити") is None
    assert r.next_status(c, "reject") == "in_progress"
    assert r.check_action(ctx(status="in_review", has_assignments=True), "approve", None) == "action_not_allowed"


def test_need_help_and_resume():
    c = ctx(status="in_progress", my_assignment="accepted", has_assignments=True)
    assert r.check_action(c, "need_help", "") == "reason_required"
    assert r.check_action(c, "need_help", "потрібен ключ") is None
    assert r.next_status(c, "need_help") == "needs_help"
    h = ctx(status="needs_help", can_manage=True, has_assignments=True)
    assert r.check_action(h, "resume", None) is None  # менеджер теж може зняти позначку
    assert r.check_action(ctx(status="needs_help"), "resume", None) == "action_not_allowed"


def test_cancel_and_reopen():
    assert r.check_action(ctx(status="in_progress", can_manage=True), "cancel", None) is None
    assert r.check_action(ctx(status="done", can_manage=True), "cancel", None) == "action_not_allowed"
    assert r.check_action(ctx(status="in_progress"), "cancel", None) == "action_not_allowed"
    assert r.check_action(ctx(status="done", can_confirm=True), "reopen", None) is None
    assert r.next_status(ctx(status="done"), "reopen") == "in_progress"
    assert r.next_status(ctx(status="cancelled"), "reopen") == "created"
    assert r.check_action(ctx(status="done", is_subtask=True, can_manage=True), "reopen", None) is None


def test_start_only_for_tasks_without_assignees():
    assert r.check_action(ctx(can_manage=True), "start", None) is None
    assert r.check_action(ctx(can_manage=True, has_assignments=True), "start", None) == "action_not_allowed"
    assert r.check_action(ctx(), "start", None) == "action_not_allowed"


def test_unknown_action_rejected():
    assert r.check_action(ctx(can_manage=True), "delete_everything", None) == "action_not_allowed"


def test_available_actions_matches_check():
    c = ctx(status="pending_acceptance", my_assignment="pending", has_assignments=True)
    assert r.available_actions(c) == ["accept", "decline"]
    assert r.available_actions(ctx(status="done")) == []


def test_settle():
    assert r.settle("pending_acceptance", ["declined"], False) == "created"
    assert r.settle("pending_acceptance", ["declined", "pending"], False) == "pending_acceptance"
    assert r.settle("created", ["pending"], False) == "pending_acceptance"
    assert r.settle("pending_acceptance", ["accepted", "pending"], False) == "in_progress"
    assert r.settle("in_progress", ["declined"], False) == "created"
    assert r.settle("in_progress", ["pending"], False) == "pending_acceptance"
    assert r.settle("in_progress", [], True) == "in_progress"  # контейнер із підзавданнями
    assert r.settle("in_review", [], False) == "in_review"
    assert r.settle("done", [], False) == "done"


def test_overdue_is_computed_and_ignores_closed():
    now = dt.datetime(2026, 12, 1, tzinfo=dt.timezone.utc)
    past, future = now - dt.timedelta(hours=1), now + dt.timedelta(hours=1)
    assert r.is_overdue("in_progress", past, now)
    assert not r.is_overdue("in_progress", future, now)
    assert not r.is_overdue("in_progress", None, now)
    assert not r.is_overdue("done", past, now) and not r.is_overdue("cancelled", past, now)


# ---- права на завдання ----
def actor(role="member", dept=None, uid=None):
    return Actor(user_id=uid or uuid.uuid4(), org_id=ORG, is_owner=role == "owner", department_id=dept,
                 is_dept_head=role == "head")


def test_task_permissions():
    author, curator, worker, outsider = (uuid.uuid4() for _ in range(4))
    t = TaskAccess(author_id=author, curator_id=curator, department_id=D1, assignee_ids=frozenset({worker}))
    assert p.can_manage_task(actor("owner"), t)
    assert p.can_manage_task(actor(uid=author), t) and p.can_manage_task(actor(uid=curator), t)
    assert p.can_manage_task(actor("head", D1), t)
    assert not p.can_manage_task(actor("head", D2), t)
    assert not p.can_manage_task(actor(uid=worker), t)
    assert p.can_view_task(actor(uid=worker), t)
    assert not p.can_view_task(actor(uid=outsider), t)
    assert not p.can_view_task(actor("member", D1), t)  # звичайний учасник того ж відділу не бачить чужих завдань
    # підтверджує куратор, а без куратора автор
    assert p.can_confirm_task(actor(uid=curator), t) and not p.can_confirm_task(actor(uid=author), t)
    t2 = TaskAccess(author_id=author, curator_id=None, department_id=D1)
    assert p.can_confirm_task(actor(uid=author), t2) and p.can_confirm_task(actor("owner"), t2)


def test_subtask_permissions_follow_parent():
    author, curator, worker = (uuid.uuid4() for _ in range(3))
    parent = TaskAccess(author_id=author, curator_id=curator, department_id=D1)
    sub = TaskAccess(author_id=author, curator_id=None, department_id=D1, assignee_ids=frozenset({worker}), parent=parent)
    assert p.can_manage_task(actor(uid=curator), sub)
    assert p.can_confirm_task(actor(uid=curator), sub)
    assert p.can_view_task(actor(uid=worker), sub)
    # виконавець підзавдання бачить головне завдання для контексту
    parent_for_worker = TaskAccess(author_id=author, curator_id=curator, department_id=D1,
                                   child_assignee_ids=frozenset({worker}))
    assert p.can_view_task(actor(uid=worker), parent_for_worker)
    assert not p.can_manage_task(actor(uid=worker), parent_for_worker)


def test_set_curator_rules():
    assert p.can_set_curator(actor("owner"), D2)
    assert p.can_set_curator(actor("head", D1), D1)
    assert not p.can_set_curator(actor("head", D1), D2)
    assert not p.can_set_curator(actor("member", D1), D1)


def test_sole_assignee_who_confirms_closes_task_directly():
    c = ctx(status="in_progress", my_assignment="accepted", has_assignments=True, sole_assignee=True, can_confirm=True)
    assert r.next_status(c, "submit") == "done"
    shared = ctx(status="in_progress", my_assignment="accepted", has_assignments=True, sole_assignee=False, can_confirm=True)
    assert r.next_status(shared, "submit") == "in_review"  # є інші виконавці
    plain = ctx(status="in_progress", my_assignment="accepted", has_assignments=True, sole_assignee=True, can_confirm=False)
    assert r.next_status(plain, "submit") == "in_review"  # перевіряє хтось інший


def test_announcement_permissions():
    from app.modules.permissions import policy as p
    assert p.can_send_announcement(actor("owner"), None) and p.can_send_announcement(actor("owner"), D2)
    assert p.can_send_announcement(actor("head", D1), D1)
    assert not p.can_send_announcement(actor("head", D1), None)  # всім може лише Голова організації
    assert not p.can_send_announcement(actor("head", D1), D2)
    assert not p.can_send_announcement(actor("member", D1), D1)
