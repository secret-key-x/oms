"""Фоновий воркер: доставка webhook на бота, нагадування про дедлайни, дні народження, прибирання.
Запуск: python -m app.worker (окремий контейнер у docker-compose). Безпечно запускати кілька копій."""
import asyncio
import logging
import signal

import httpx

from app.core.db import SessionLocal
from app.modules.inbound import service as inbound
from app.modules.notifications import scheduler
from app.modules.push import service as push
from app.modules.webhooks import delivery

log = logging.getLogger("oms.worker")


async def delivery_loop(stop: asyncio.Event) -> None:
    async with httpx.AsyncClient(follow_redirects=False) as client:  # редіректи вимкнені: вони могли б обійти захист від SSRF
        while not stop.is_set():
            try:
                n = await delivery.run_once(SessionLocal, client)
            except Exception:
                log.exception("помилка циклу доставки")
                n = 0
            if n == 0:
                await _sleep(stop, 2)


async def inbound_loop(stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            n = await inbound.run_once(SessionLocal)
        except Exception:
            log.exception("помилка циклу вхідних подій")
            n = 0
        if n == 0:
            await _sleep(stop, 2)


async def push_loop(stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            n = await push.run_once(SessionLocal)
        except Exception:
            log.exception("помилка циклу Web Push")
            n = 0
        if n == 0:
            await _sleep(stop, 3)


async def scheduler_loop(stop: asyncio.Event) -> None:
    ticks = 0
    while not stop.is_set():
        for name, job in (("нагадування", scheduler.run_reminders), ("дні народження", scheduler.run_birthdays)):
            try:
                await job(SessionLocal)
            except Exception:
                log.exception("помилка завдання «%s»", name)
        if ticks % 60 == 0:  # прибирання раз на годину
            try:
                await scheduler.run_cleanup(SessionLocal)
            except Exception:
                log.exception("помилка прибирання")
        ticks += 1
        await _sleep(stop, 60)


async def _sleep(stop: asyncio.Event, seconds: float) -> None:
    try:
        await asyncio.wait_for(stop.wait(), timeout=seconds)
    except asyncio.TimeoutError:
        pass


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    log.info("воркер запущено")
    await asyncio.gather(delivery_loop(stop), inbound_loop(stop), push_loop(stop), scheduler_loop(stop))
    log.info("воркер зупинено")


if __name__ == "__main__":
    asyncio.run(main())
