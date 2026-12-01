"""Відправка Web Push. Бібліотека pywebpush синхронна, тому виконується в потоці. Імпорт лінивий: без VAPID вона не потрібна."""
import asyncio
import json

from app.core.config import get_settings


def _send_sync(subscription: dict, payload: dict) -> tuple[int | None, str | None]:
    from pywebpush import WebPushException, webpush

    s = get_settings()
    try:
        resp = webpush(subscription_info=subscription, data=json.dumps(payload, ensure_ascii=False),
                       vapid_private_key=s.vapid_private_key, vapid_claims={"sub": s.vapid_subject}, ttl=86400)
        return resp.status_code, None
    except WebPushException as e:
        code = getattr(getattr(e, "response", None), "status_code", None)
        return code, str(e)[:300]


async def send_web_push(subscription: dict, payload: dict) -> tuple[int | None, str | None]:
    """Повертає (HTTP-статус або None, текст помилки)."""
    return await asyncio.to_thread(_send_sync, subscription, payload)
