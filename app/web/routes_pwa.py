"""PWA: маніфест, service worker і сторінка офлайн. Без авторизації, тут немає персональних даних."""
from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import FileResponse

router = APIRouter()
STATIC = Path(__file__).parent / "static"


@router.get("/manifest.webmanifest", include_in_schema=False)
async def manifest():
    return FileResponse(STATIC / "manifest.webmanifest", media_type="application/manifest+json",
                        headers={"Cache-Control": "public, max-age=3600"})


@router.get("/sw.js", include_in_schema=False)
async def service_worker():
    # no-cache: браузер завжди перевіряє нову версію воркера
    return FileResponse(STATIC / "sw.js", media_type="application/javascript",
                        headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"})


@router.get("/offline", include_in_schema=False)
async def offline():
    return FileResponse(STATIC / "offline.html", media_type="text/html")
