"""FastAPI application entry point for ReachAI beta."""
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from fastapi.exceptions import RequestValidationError
from starlette.middleware.base import BaseHTTPMiddleware

from app.api import admin, auth, calendar_status, calendly_oauth, chat, conversations, debug, directory, google_oauth, health, knowledge, master_calendar, onboarding, outlook_oauth, reports, services, site_extract, staff, version, webhooks, widget, workspaces
from app.core.config import get_settings


settings = get_settings()

logging.basicConfig(
    level=getattr(logging, settings.log_level.upper(), logging.INFO),
    format="%(asctime)s %(levelname)s %(name)s :: %(message)s",
)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    import asyncio
    import os
    from alembic.config import Config
    from alembic import command as alembic_command

    def _run_migrations():
        ini_path = os.path.join(os.path.dirname(__file__), "..", "..", "alembic.ini")
        cfg = Config(os.path.abspath(ini_path))
        alembic_command.upgrade(cfg, "head")

    try:
        await asyncio.to_thread(_run_migrations)
        logger.info("Database migrations applied")
    except Exception as e:
        logger.error("Migration failed — continuing anyway: %s", e)

    logger.info("ReachAI API starting · environment=%s", settings.environment)
    logger.info("CORS origins: %s", settings.cors_origins)

    try:
        from app.services.demo_workspace import ensure_demo_workspace
        await ensure_demo_workspace()
    except Exception as e:
        logger.error("Demo workspace seed failed — continuing anyway: %s", e)

    yield
    logger.info("ReachAI API shutting down")


app = FastAPI(
    title="ReachAI API",
    description="Self-serve AI front desk for SMBs - beta",
    version="0.1.0",
    lifespan=lifespan,
    docs_url="/docs" if settings.environment != "production" else None,
    redoc_url=None,
    openapi_url="/openapi.json" if settings.environment != "production" else None,
)


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        if settings.environment == "production":
            response.headers.setdefault(
                "Strict-Transport-Security",
                "max-age=31536000; includeSubDomains",
            )
        return response


app.add_middleware(SecurityHeadersMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=False,
    allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["*"],
    max_age=600,
)


app.include_router(health.router)
app.include_router(admin.router)
app.include_router(workspaces.router)
app.include_router(staff.router)
app.include_router(master_calendar.router)
app.include_router(directory.router)
app.include_router(auth.router)
app.include_router(onboarding.router)
app.include_router(site_extract.router)
app.include_router(google_oauth.router)
app.include_router(outlook_oauth.router)
app.include_router(calendar_status.router)
app.include_router(calendly_oauth.router)
app.include_router(chat.router)
app.include_router(knowledge.router)
app.include_router(services.router)
app.include_router(conversations.router)
app.include_router(reports.router)
app.include_router(widget.router)
app.include_router(debug.router)
app.include_router(version.router)
app.include_router(webhooks.router)


@app.get("/v1/ping")
async def ping():
    return {"status": "ok", "service": "reachai-api"}


@app.get("/")
async def root():
    return {
        "service": "ReachAI API",
        "status": "ok",
        "version": "0.1.0",
        "docs": "/docs" if settings.environment != "production" else "disabled-in-production",
    }


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request, exc):
    return JSONResponse(
        status_code=422,
        content={"detail": "Validation error", "errors": jsonable_encoder(exc.errors())},
    )
