from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.db import get_session
from app.modules.auth.service import AuthContext
from app.modules.push import service as push
from app.web.deps import csrf_protect, current

router = APIRouter(prefix="/push", dependencies=[Depends(csrf_protect)])


class Keys(BaseModel):
    p256dh: str = Field(max_length=200)
    auth: str = Field(max_length=100)


class Subscription(BaseModel):
    endpoint: str = Field(max_length=600)
    keys: Keys


class Unsubscribe(BaseModel):
    endpoint: str = Field(max_length=600)


@router.get("/config")
async def config(ctx: AuthContext = Depends(current), session: AsyncSession = Depends(get_session)):
    enabled = push.push_configured()
    return {"enabled": enabled, "public_key": get_settings().vapid_public_key if enabled else None,
            "subscriptions": await push.subscription_count(session, ctx.actor.org_id, ctx.actor.user_id)}


@router.post("/subscribe")
async def subscribe(request: Request, body: Subscription, ctx: AuthContext = Depends(current),
                    session: AsyncSession = Depends(get_session)):
    await push.subscribe(session, ctx.actor.org_id, ctx.actor.user_id, body.endpoint, body.keys.p256dh, body.keys.auth,
                         request.headers.get("user-agent"))
    await session.commit()
    return {"ok": True}


@router.post("/unsubscribe")
async def unsubscribe(body: Unsubscribe, ctx: AuthContext = Depends(current), session: AsyncSession = Depends(get_session)):
    await push.unsubscribe(session, ctx.actor.org_id, ctx.actor.user_id, body.endpoint)
    await session.commit()
    return {"ok": True}
