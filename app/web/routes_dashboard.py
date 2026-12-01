from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.modules.auth.service import AuthContext
from app.modules.dashboard import calendar_utils as cu
from app.modules.dashboard import service as dashboard
from app.web.deps import csrf_protect, current, render
from app.web.routes_tasks import SCOPES

router = APIRouter(dependencies=[Depends(csrf_protect)])


@router.get("/calendar")
async def calendar_page(request: Request, month: str = "", scope: str = "mine", ctx: AuthContext = Depends(current),
                        session: AsyncSession = Depends(get_session)):
    scope = scope if scope in SCOPES else "mine"
    from zoneinfo import ZoneInfo
    import datetime as dt
    today = dt.datetime.now(ZoneInfo(ctx.tz)).date()
    year, mon = cu.parse_month(month, today)
    view = await dashboard.month_view(session, ctx.actor.org_id, ctx.actor, ctx.tz, year, mon, scope)
    return render(request, "calendar.html", ctx, cal=view, scope=scope)
