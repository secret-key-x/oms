"""Замір часу ключових сторінок на великому наборі даних. ЗАПУСКАТИ ЛИШЕ НА ТЕСТОВІЙ БАЗІ:
    DATABASE_URL=postgresql+asyncpg://oms:oms@localhost:5432/oms_scratch python -m scripts.loadcheck --members 500 --tasks 20000
Скрипт створює окрему організацію loadcheck і нічого не видаляє. Повторний запуск додає ще одну організацію зі slug loadcheck-N."""
import argparse
import asyncio
import random
import time
import uuid

from sqlalchemy import func, insert, select

from app.core.db import SessionLocal
from app.models import Department, DepartmentMembership, Organization, Project, Task, TaskAssignment, User
from app.models.base import utcnow
from app.modules.analytics import service as analytics
from app.modules.audit import viewer
from app.modules.dashboard import service as dashboard
from app.modules.notifications import service as notif
from app.modules.permissions.policy import Actor
from app.modules.projects import service as projects
from app.modules.tasks import service as tasks

import datetime as dt

STATUSES = ["created", "pending_acceptance", "in_progress", "needs_help", "in_review", "done", "done", "cancelled"]


async def seed(members: int, n_tasks: int):
    rnd = random.Random(1)
    async with SessionLocal() as s:
        slug = f"loadcheck-{uuid.uuid4().hex[:6]}"
        org = Organization(name=slug, slug=slug)
        s.add(org)
        await s.flush()
        owner_id = uuid.uuid4()
        users = [dict(id=owner_id, organization_id=org.id, first_name="Голова", last_name="Тест", org_role="owner", is_active=True)]
        users += [dict(id=uuid.uuid4(), organization_id=org.id, first_name=f"Ім{i}", last_name=f"Прізв{i}", org_role="member", is_active=True)
                  for i in range(members)]
        depts = [Department(organization_id=org.id, name=f"Відділ {i}") for i in range(10)]
        s.add_all(depts)
        projs = [Project(organization_id=org.id, name=f"Проєкт {i}", status="active", created_by=owner_id, lead_id=owner_id,
                         department_id=rnd.choice(depts).id) for i in range(20)]
        await s.flush()
        await s.execute(insert(User), users)
        s.add_all(projs)
        await s.flush()
        await s.execute(insert(DepartmentMembership), [dict(id=uuid.uuid4(), organization_id=org.id, user_id=u["id"], department_id=depts[i % 10].id,
                                                            is_head=False) for i, u in enumerate(users[1:])])
        now = utcnow()
        rows, assigns = [], []
        for i in range(n_tasks):
            st = rnd.choice(STATUSES)
            created = now - dt.timedelta(days=rnd.randint(0, 180))
            tid = uuid.uuid4()
            rows.append(dict(id=tid, organization_id=org.id, project_id=rnd.choice(projs).id if rnd.random() < 0.8 else None, title=f"Завдання {i}", status=st, priority=rnd.choice(["low", "normal", "high", "critical"]),
                             author_id=owner_id, department_id=rnd.choice(depts).id, created_at=created, updated_at=created,
                             deadline=now + dt.timedelta(days=rnd.randint(-30, 30)) if rnd.random() < 0.8 else None,
                             completed_at=created + dt.timedelta(days=rnd.randint(1, 20)) if st == "done" else None,
                             requires_report=False, reminder_step=0))
            if rnd.random() < 0.7:
                assigns.append(dict(id=uuid.uuid4(), organization_id=org.id, task_id=tid, user_id=rnd.choice(users[1:])["id"],
                                    status=rnd.choice(["pending", "accepted"]), created_at=created))
        for i in range(0, len(rows), 2000):
            await s.execute(insert(Task), rows[i:i + 2000])
        for i in range(0, len(assigns), 2000):
            await s.execute(insert(TaskAssignment), assigns[i:i + 2000])
        await s.commit()
        return org.id, owner_id, users[1]["id"], projs[0].id


async def timed(name, coro_factory, runs=3, budget_ms=300):
    best = None
    for _ in range(runs):
        t0 = time.perf_counter()
        await coro_factory()
        ms = (time.perf_counter() - t0) * 1000
        best = ms if best is None else min(best, ms)
    print(f"{'ПОВІЛЬНО' if best > budget_ms else 'ok':9} {best:8.1f} мс  {name}")


async def main(members: int, n_tasks: int):
    org, owner_id, member_id, project_id = await seed(members, n_tasks)
    owner = Actor(user_id=owner_id, org_id=org, is_owner=True)
    member = Actor(user_id=member_id, org_id=org, is_owner=False)
    print(f"Організація {org}: {members} учасників, {n_tasks} завдань\n")
    async with SessionLocal() as s:
        await timed("головна (Голова організації)", lambda: dashboard.build_dashboard(s, org, owner, "Europe/Kyiv"))
        await timed("головна (учасник)", lambda: dashboard.build_dashboard(s, org, member, "Europe/Kyiv"))
        await timed("список «Під моїм керівництвом», сторінка 1", lambda: tasks.list_tasks(s, org, owner, scope="managed", status="open", limit=25, offset=0))
        await timed("список «Мої» учасника", lambda: tasks.list_tasks(s, org, member, scope="mine", status="open", limit=25, offset=0))
        await timed("календар на місяць", lambda: dashboard.month_view(s, org, owner, "Europe/Kyiv", utcnow().year, utcnow().month, "managed"))
        await timed("аналітика за 90 днів", lambda: analytics.build(s, org, "Europe/Kyiv", 90, None, True))
        await timed("експорт CSV (дані)", lambda: analytics.export_rows(s, org, "Europe/Kyiv", 90, None), budget_ms=1500)
        await timed("список проєктів (Голова організації)", lambda: projects.list_projects(s, org, owner, "Europe/Kyiv", "active"))
        await timed("список проєктів (учасник)", lambda: projects.list_projects(s, org, member, "Europe/Kyiv", "active"))
        await timed("дошка проєкту (Голова організації)", lambda: projects.board(s, org, owner, "Europe/Kyiv", project_id))
        await timed("дошка проєкту (учасник)", lambda: projects.board(s, org, member, "Europe/Kyiv", project_id))
        await timed("журнал подій", lambda: viewer.list_entries(s, org, "Europe/Kyiv"))
        await timed("лічильник непрочитаних", lambda: notif.unread_count(s, org, member_id), budget_ms=50)
    print("\nЯкщо щось позначено ПОВІЛЬНО, виконайте EXPLAIN (ANALYZE) для відповідного запиту й додайте індекс.")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--members", type=int, default=500)
    ap.add_argument("--tasks", type=int, default=20000)
    a = ap.parse_args()
    asyncio.run(main(a.members, a.tasks))
