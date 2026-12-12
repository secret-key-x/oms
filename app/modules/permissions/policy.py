"""Чисті функції прав без доступу до БД. Усі перевірки доступу проходять тут."""
import uuid
from dataclasses import dataclass


@dataclass(frozen=True)
class Actor:
    user_id: uuid.UUID
    org_id: uuid.UUID
    is_owner: bool
    department_id: uuid.UUID | None = None
    is_dept_head: bool = False


def can_create_department(a: Actor) -> bool:
    return a.is_owner


def can_delete_department(a: Actor) -> bool:
    return a.is_owner


def can_assign_head(a: Actor) -> bool:
    return a.is_owner


def can_manage_members(a: Actor) -> bool:
    """Додавати, переводити і видаляти учасників може лише Голова організації."""
    return a.is_owner


def can_manage_api_keys(a: Actor) -> bool:
    return a.is_owner


def can_manage_integrations(a: Actor) -> bool:
    return a.is_owner


def can_view_department(a: Actor, department_id: uuid.UUID) -> bool:
    return a.is_owner or (a.department_id is not None and a.department_id == department_id)


def can_view_member(a: Actor, target_user_id: uuid.UUID, target_department_id: uuid.UUID | None) -> bool:
    if a.is_owner or a.user_id == target_user_id:
        return True
    return a.department_id is not None and a.department_id == target_department_id


def can_create_task(a: Actor) -> bool:
    return a.is_owner or a.is_dept_head


def can_assign_task(a: Actor, assignee_department_id: uuid.UUID | None) -> bool:
    """Голова організації призначає будь-кого, голова відділу лише зі свого відділу."""
    if a.is_owner:
        return True
    if a.is_dept_head:
        return a.department_id is not None and assignee_department_id == a.department_id
    return False


def visible_department_scope(a: Actor) -> uuid.UUID | None:
    """None означає «усі відділи» (лише для Голови організації)."""
    return None if a.is_owner else a.department_id


# ---------------- завдання ----------------
@dataclass(frozen=True)
class TaskAccess:
    """Знімок учасників завдання для перевірки прав. Для підзавдання parent містить дані головного."""

    author_id: uuid.UUID
    curator_id: uuid.UUID | None
    department_id: uuid.UUID | None
    assignee_ids: frozenset = frozenset()
    child_assignee_ids: frozenset = frozenset()
    parent: "TaskAccess | None" = None
    delegated_department_id: uuid.UUID | None = None  # відділ, якому доручено призначити виконавця
    child_delegated_department_ids: frozenset = frozenset()  # відділи, яким доручено підзавдання цього завдання


def can_manage_task(a: Actor, t: TaskAccess) -> bool:
    """Керує завданням: Голова організації, автор, куратор (також головного завдання) і голова відділу завдання."""
    if a.is_owner:
        return True
    ids = {t.author_id, t.curator_id}
    dept = t.department_id
    if t.parent is not None:
        ids |= {t.parent.author_id, t.parent.curator_id}
        dept = dept or t.parent.department_id
    if a.user_id in ids:
        return True
    if not (a.is_dept_head and a.department_id is not None):
        return False
    delegated = {t.delegated_department_id} | ({t.parent.delegated_department_id} if t.parent is not None else set())
    return a.department_id == dept or a.department_id in delegated  # голова відділу, якому доручено завдання, ним керує


def can_confirm_task(a: Actor, t: TaskAccess) -> bool:
    """Підтверджує кінцевий результат куратор, а якщо куратора немає, то автор. Голова організації завжди може."""
    if a.is_owner:
        return True
    base = t.parent or t
    return a.user_id == (base.curator_id or base.author_id)


def can_view_task(a: Actor, t: TaskAccess) -> bool:
    if can_manage_task(a, t):
        return True
    if a.user_id in t.assignee_ids or a.user_id in t.child_assignee_ids:
        return True
    if a.is_dept_head and a.department_id is not None and a.department_id in t.child_delegated_department_ids:
        return True  # підзавдання доручено його відділу: головне завдання бачить для контексту
    return t.parent is not None and a.user_id in t.parent.assignee_ids


def can_set_curator(a: Actor, curator_department_id: uuid.UUID | None) -> bool:
    """Голова організації обирає будь-кого, голова відділу лише людину зі свого відділу."""
    if a.is_owner:
        return True
    return a.is_dept_head and a.department_id is not None and curator_department_id == a.department_id


def can_send_announcement(a: Actor, department_id: uuid.UUID | None) -> bool:
    """Голова організації пише всім або будь-якому відділу, голова відділу лише своєму відділу."""
    if a.is_owner:
        return True
    return a.is_dept_head and a.department_id is not None and department_id == a.department_id


def can_view_audit(a: Actor) -> bool:
    return a.is_owner


# ---------------- проєкти ----------------
@dataclass(frozen=True)
class ProjectAccess:
    created_by: uuid.UUID
    lead_id: uuid.UUID | None
    department_id: uuid.UUID | None
    is_participant: bool = False  # у проєкті є завдання, які бачить ця людина


def can_create_project(a: Actor) -> bool:
    return a.is_owner or a.is_dept_head


def can_manage_project(a: Actor, p: ProjectAccess) -> bool:
    """Керує проєктом: Голова організації, автор, керівник проєкту і голова відділу проєкту."""
    if a.is_owner or a.user_id in (p.created_by, p.lead_id):
        return True
    return a.is_dept_head and a.department_id is not None and a.department_id == p.department_id


def can_view_project(a: Actor, p: ProjectAccess) -> bool:
    return can_manage_project(a, p) or p.is_participant


def can_set_project_department(a: Actor, department_id: uuid.UUID | None) -> bool:
    if a.is_owner:
        return True
    return a.is_dept_head and a.department_id is not None and department_id == a.department_id


# ---------------- опитування часу ----------------
@dataclass(frozen=True)
class MeetingAccess:
    created_by: uuid.UUID
    kind: str  # team | public
    department_id: uuid.UUID | None


def can_create_meeting(a: Actor) -> bool:
    return a.is_owner or a.is_dept_head


def can_manage_meeting(a: Actor, m: MeetingAccess) -> bool:
    """Керує: Голова організації, автор і (для командних) голова відділу аудиторії."""
    if a.is_owner or a.user_id == m.created_by:
        return True
    return m.kind == "team" and a.is_dept_head and a.department_id is not None and a.department_id == m.department_id


def can_respond_meeting(a: Actor, m: MeetingAccess) -> bool:
    """Відповідають на командне опитування (зі входом): уся організація або відділ аудиторії; Голова й автор завжди."""
    if m.kind != "team":
        return False
    if m.department_id is None or a.is_owner or a.user_id == m.created_by:
        return True
    return a.department_id is not None and a.department_id == m.department_id


def can_view_meeting(a: Actor, m: MeetingAccess) -> bool:
    return can_manage_meeting(a, m) or can_respond_meeting(a, m)


def can_attach_to_task(a: Actor, t: TaskAccess) -> bool:
    """Додавати файли до завдання можуть ті, хто ним керує, і його виконавці (бачити файли можуть усі, хто бачить завдання)."""
    return can_manage_task(a, t) or a.user_id in t.assignee_ids


# >>> dept-assignee:policy
def can_delegate_task(a: Actor) -> bool:
    """Обирати відділ виконавцем може Голова організації (голова відділу призначає людей зі свого відділу й так)."""
    return a.is_owner
# <<< dept-assignee:policy
