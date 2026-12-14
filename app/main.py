from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from starlette.exceptions import HTTPException

from app.core.db import engine
from app.core.errors import DomainError
from app.modules.integration_api.router import router as integration_router
from app.web import nav as navigation
from app.web.deps import NeedLogin, render
from app.web.routes_auth import router as auth_router
from app.web.routes_analytics import router as analytics_router
from app.web.routes_audit import router as audit_router
from app.web.routes_dashboard import router as dashboard_router
from app.web.routes_hooks import router as hooks_router
from app.web.routes_integrations import router as integrations_router
from app.web.routes_notifications import router as notifications_router
from app.web.routes_push import router as push_router
from app.web.routes_projects import router as projects_router
from app.web.routes_pwa import router as pwa_router
from app.web.routes_org import router as org_router
from app.web.routes_attachments import router as attachments_router
from app.web.routes_meetings import router as meetings_router
from app.web.routes_public_meetings import router as public_meetings_router
from app.web.routes_tasks import router as tasks_router
from app.web.routes_reminders import router as reminders_router

CSP = ("default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self' https://telegram.org; "
       "frame-ancestors 'self' https://web.telegram.org https://*.telegram.org; base-uri 'none'; form-action 'self'")


def _wants_json(request: Request) -> bool:
    return request.url.path.startswith(("/api/", "/hooks/", "/push/")) or request.headers.get("content-type", "").startswith("application/json")


def create_app() -> FastAPI:
    app = FastAPI(title="OMS", docs_url="/api/docs", openapi_url="/api/openapi.json", redoc_url=None)
    app.add_middleware(GZipMiddleware, minimum_size=600)  # менше трафіку на мобільному інтернеті

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        resp = await call_next(request)
        replace = navigation.replace_url(request.headers, request.url.path, request.url.query)
        if replace:  # дія на сторінці не додає в історію браузера ще один запис про ту саму сторінку
            resp.headers["HX-Replace-Url"] = replace
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("Referrer-Policy", "same-origin")
        if not request.url.path.startswith("/api/"):
            resp.headers.setdefault("Content-Security-Policy", CSP)
        return resp

    @app.exception_handler(NeedLogin)
    async def need_login(request: Request, exc: NeedLogin):
        if request.headers.get("HX-Request"):
            return Response(status_code=200, headers={"HX-Redirect": "/login"})
        return Response(status_code=303, headers={"Location": "/login"})

    @app.exception_handler(DomainError)
    async def domain_error(request: Request, exc: DomainError):
        if _wants_json(request):
            return JSONResponse({"error": {"code": exc.code, "message": exc.message}}, status_code=exc.status)
        return render(request, "error.html", None, status_code=exc.status, title=exc.message)

    @app.exception_handler(IntegrityError)
    async def integrity_error(request: Request, exc: IntegrityError):
        body = {"error": {"code": "conflict", "message": "Конфлікт унікальності. Повторіть запит."}}
        return JSONResponse(body, status_code=409)

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException):
        if _wants_json(request):
            return JSONResponse({"error": {"code": "http_error", "message": str(exc.detail)}}, status_code=exc.status_code)
        return render(request, "error.html", None, status_code=exc.status_code, title=str(exc.detail))

    @app.get("/healthz", include_in_schema=False)
    async def healthz():
        async with engine.connect() as conn:
            await conn.execute(text("select 1"))
        return {"status": "ok"}

    app.mount("/static", StaticFiles(directory=Path(__file__).parent / "web" / "static"), name="static")
    app.include_router(integration_router)
    app.include_router(auth_router)
    app.include_router(org_router)
    app.include_router(tasks_router)
    app.include_router(reminders_router)
    app.include_router(projects_router)
    app.include_router(dashboard_router)
    app.include_router(notifications_router)
    app.include_router(integrations_router)
    app.include_router(hooks_router)
    app.include_router(analytics_router)
    app.include_router(audit_router)
    app.include_router(push_router)
    app.include_router(meetings_router)
    app.include_router(public_meetings_router)
    app.include_router(attachments_router)
    app.include_router(pwa_router)
    return app


app = create_app()
