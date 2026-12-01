import csv
import io
import uuid

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.errors import DomainError
from app.modules.analytics import helpers as h
from app.modules.analytics import service as analytics
from app.modules.auth.service import AuthContext
from app.modules.departments import service as departments
from app.modules.projects import service as projects_service
from app.web.deps import csrf_protect, current, parse_uuid, render

router = APIRouter(dependencies=[Depends(csrf_protect)])


def _params(ctx: AuthContext, days: int, department: str) -> tuple[int, uuid.UUID | None]:
    if not h.can_view_analytics(ctx.actor):
        raise DomainError("forbidden", 403)
    days = days if days in h.PERIODS else 30
    try:
        requested = parse_uuid(department)
    except DomainError:
        requested = None
    return days, h.analytics_department(ctx.actor, requested)


@router.get("/analytics")
async def analytics_page(request: Request, days: int = 30, department: str = "", ctx: AuthContext = Depends(current),
                         session: AsyncSession = Depends(get_session)):
    days, dept = _params(ctx, days, department)
    scope_name = None
    if dept is not None:
        try:
            scope_name = (await departments.get_department(session, ctx.actor.org_id, dept)).name
        except DomainError:
            dept = None  # невідомий відділ у параметрі: показуємо всю організацію
    data = await analytics.build(session, ctx.actor.org_id, ctx.tz, days, dept,
                                 include_departments=ctx.actor.is_owner and dept is None)
    depts = [r[0] for r in await departments.list_departments(session, ctx.actor.org_id)] if ctx.actor.is_owner else []
    return render(request, "analytics.html", ctx, a=data, days=days, periods=h.PERIODS, depts=depts, selected_dept=dept,
                  scope_name=scope_name, project_rows=await projects_service.overview(session, ctx.actor.org_id, ctx.tz, dept))


@router.get("/analytics/export.csv")
async def export_csv(days: int = 30, department: str = "", ctx: AuthContext = Depends(current),
                     session: AsyncSession = Depends(get_session)):
    days, dept = _params(ctx, days, department)
    rows = await analytics.export_rows(session, ctx.actor.org_id, ctx.tz, days, dept)
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(analytics.EXPORT_HEADER)
    for row in rows:
        writer.writerow([h.csv_cell(c) for c in row])
    body = "\ufeff" + buf.getvalue()  # BOM, щоб Excel правильно читав кирилицю
    return Response(body, media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="oms-tasks.csv"', "Cache-Control": "no-store"})
