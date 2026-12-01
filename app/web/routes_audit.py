from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.errors import DomainError
from app.modules.audit import labels, viewer
from app.modules.auth.service import AuthContext
from app.modules.permissions import policy
from app.web.deps import csrf_protect, current, render

router = APIRouter(dependencies=[Depends(csrf_protect)])
PAGE = 50


@router.get("/audit")
async def audit_page(request: Request, category: str = "all", actor: str = "", date_from: str = "", date_to: str = "",
                     page: int = 1, ctx: AuthContext = Depends(current), session: AsyncSession = Depends(get_session)):
    if not policy.can_view_audit(ctx.actor):
        raise DomainError("forbidden", 403)
    category = category if category in labels.CATEGORIES else "all"
    page = max(page, 1)
    entries, total = await viewer.list_entries(
        session, ctx.actor.org_id, ctx.tz, category=category, actor=actor, date_from=viewer.parse_date(date_from),
        date_to=viewer.parse_date(date_to), limit=PAGE, offset=(page - 1) * PAGE)
    return render(request, "audit.html", ctx, entries=entries, total=total, page=page, pages=max((total + PAGE - 1) // PAGE, 1),
                  category=category, actor_filter=actor, date_from=date_from, date_to=date_to,
                  categories={k: v[0] for k, v in labels.CATEGORIES.items()}, actors=await viewer.actor_options(session, ctx.actor.org_id))
