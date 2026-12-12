import uuid

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import DomainError
from app.models import Department, DepartmentMembership, Meeting, Project, Task, User
from app.modules.audit import service as audit
from app.modules.audit.service import AuditActor


async def get_department(session: AsyncSession, org_id: uuid.UUID, dept_id: uuid.UUID) -> Department:
    d = (await session.execute(
        select(Department).where(Department.organization_id == org_id, Department.id == dept_id)
    )).scalar_one_or_none()
    if d is None:
        raise DomainError("department_not_found", 404)
    return d


async def list_departments(session: AsyncSession, org_id: uuid.UUID, only_id: uuid.UUID | None = None):
    """Повертає рядки (Department, кількість учасників, голова або None)."""
    count_sq = (
        select(DepartmentMembership.department_id, func.count().label("n"))
        .where(DepartmentMembership.organization_id == org_id)
        .group_by(DepartmentMembership.department_id).subquery()
    )
    head_sq = (
        select(DepartmentMembership.department_id, User.first_name, User.last_name)
        .join(User, (User.id == DepartmentMembership.user_id) & (User.organization_id == org_id))
        .where(DepartmentMembership.organization_id == org_id, DepartmentMembership.is_head.is_(True))
        .subquery()
    )
    stmt = (
        select(Department, func.coalesce(count_sq.c.n, 0), head_sq.c.first_name, head_sq.c.last_name)
        .outerjoin(count_sq, count_sq.c.department_id == Department.id)
        .outerjoin(head_sq, head_sq.c.department_id == Department.id)
        .where(Department.organization_id == org_id)
        .order_by(Department.name)
    )
    if only_id is not None:
        stmt = stmt.where(Department.id == only_id)
    return (await session.execute(stmt)).all()


async def create_department(
    session: AsyncSession, org_id: uuid.UUID, name: str, description: str | None, actor: AuditActor
) -> Department:
    name = " ".join(name.split())
    if not name or len(name) > 200:
        raise DomainError("invalid_input")
    exists = (await session.execute(
        select(Department.id).where(Department.organization_id == org_id, func.lower(Department.name) == name.lower())
    )).first()
    if exists:
        raise DomainError("department_exists", 409)
    d = Department(organization_id=org_id, name=name, description=(description or "").strip() or None)
    session.add(d)
    await session.flush()
    audit.record(session, org_id, "department.created", "department", d.id, actor, {"name": name})
    return d


async def delete_department(session: AsyncSession, org_id: uuid.UUID, dept_id: uuid.UUID, actor: AuditActor) -> None:
    d = await get_department(session, org_id, dept_id)
    memberships = (await session.execute(
        select(DepartmentMembership).where(
            DepartmentMembership.organization_id == org_id, DepartmentMembership.department_id == dept_id
        )
    )).scalars().all()
    if any(not m.is_head for m in memberships):
        raise DomainError("department_not_empty", 409)
    has_tasks = (await session.execute(select(Task.id).where(
        Task.organization_id == org_id, or_(Task.department_id == dept_id, Task.delegated_department_id == dept_id)).limit(1))).first()
    if has_tasks:
        raise DomainError("department_has_tasks", 409)
    has_projects = (await session.execute(select(Project.id).where(
        Project.organization_id == org_id, Project.department_id == dept_id).limit(1))).first()
    if has_projects:
        raise DomainError("department_has_projects", 409)
    has_meetings = (await session.execute(select(Meeting.id).where(
        Meeting.organization_id == org_id, Meeting.department_id == dept_id).limit(1))).first()
    if has_meetings:
        raise DomainError("department_has_meetings", 409)
    for m in memberships:  # лишилась лише голова: знімаємо її разом із відділом
        await session.delete(m)
    await session.flush()
    await session.delete(d)
    audit.record(session, org_id, "department.deleted", "department", dept_id, actor, {"name": d.name})


async def set_head(
    session: AsyncSession, org_id: uuid.UUID, dept_id: uuid.UUID, user_id: uuid.UUID | None, actor: AuditActor
) -> None:
    await get_department(session, org_id, dept_id)
    current = (await session.execute(
        select(DepartmentMembership).where(
            DepartmentMembership.organization_id == org_id,
            DepartmentMembership.department_id == dept_id,
            DepartmentMembership.is_head.is_(True),
        )
    )).scalar_one_or_none()
    if user_id is None:
        if current:
            current.is_head = False
            audit.record(session, org_id, "department.head_cleared", "department", dept_id, actor,
                         {"user_id": current.user_id})
        return
    target = (await session.execute(
        select(DepartmentMembership).where(
            DepartmentMembership.organization_id == org_id,
            DepartmentMembership.department_id == dept_id,
            DepartmentMembership.user_id == user_id,
        )
    )).scalar_one_or_none()
    if target is None:
        raise DomainError("head_must_be_member", 409)
    if current and current.id == target.id:
        return
    if current:
        current.is_head = False
        await session.flush()  # частковий унікальний індекс: спершу знімаємо старого голову
    target.is_head = True
    audit.record(session, org_id, "department.head_set", "department", dept_id, actor, {"user_id": user_id})


async def update_department(
    session: AsyncSession, org_id: uuid.UUID, dept_id: uuid.UUID, name: str, description: str | None, actor: AuditActor
) -> Department:
    d = await get_department(session, org_id, dept_id)
    name = " ".join((name or "").split())
    description = (description or "").strip() or None
    if not name or len(name) > 200 or (description and len(description) > 4000):
        raise DomainError("invalid_input")
    clash = (await session.execute(select(Department.id).where(
        Department.organization_id == org_id, func.lower(Department.name) == name.lower(), Department.id != dept_id
    ))).first()
    if clash:
        raise DomainError("department_exists", 409)
    changes: dict = {}
    if d.name != name:
        changes["name"] = (d.name, name)
        d.name = name
    if d.description != description:
        changes["description"] = (d.description, description)
        d.description = description
    if changes:
        audit.record(session, org_id, "department.updated", "department", d.id, actor, changes)
        await session.flush()
    return d
