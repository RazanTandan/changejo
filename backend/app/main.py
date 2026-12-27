"""FastAPI application entry point."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api.routes import config, health, history, monitors, notifications
from app.api.schemas.errors import ErrorResponse, FieldError
from app.core.config import Settings, get_settings
from app.core.logging import configure_logging
from app.db.migrate import run_migrations
from app.db.session import create_engine, create_sessionmaker
from app.services.checks import CheckRunner, recover_interrupted_runs
from app.services.errors import ServiceError
from app.services.extraction_runner import ExtractionRunner
from app.services.notifications import TelegramNotifier
from app.services.safe_fetcher import SafeFetcher
from app.services.scheduler import Scheduler

logger = logging.getLogger(__name__)


def _error(
    status_code: int, detail: str, code: str, errors: list[FieldError] | None = None
) -> JSONResponse:
    body = ErrorResponse(detail=detail, code=code, errors=errors)
    return JSONResponse(status_code=status_code, content=body.model_dump(exclude_none=True))


def create_app(
    settings: Settings | None = None,
    fetcher: SafeFetcher | None = None,
    notifier: TelegramNotifier | None = None,
    extraction: ExtractionRunner | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    # Optional Telegram (None when not configured; tests may pass a fake).
    notifier = notifier or TelegramNotifier.from_settings(settings)
    configure_logging(settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # Startup: open the database and bring its schema up to date.
        engine = create_engine(settings.database_path)
        await run_migrations(engine)
        app.state.engine = engine
        sessionmaker = create_sessionmaker(engine)
        app.state.sessionmaker = sessionmaker
        # Checks still marked "running" were cut off by a crash or forced stop.
        await recover_interrupted_runs(sessionmaker)
        # One shared fetcher: its concurrency limit applies to the whole app.
        app.state.fetcher = fetcher or SafeFetcher.from_settings(settings)
        app.state.notifier = notifier
        # One shared extraction runner: its worker limit covers checks and previews.
        app.state.extraction = extraction or ExtractionRunner.from_settings(settings)
        runner = CheckRunner(
            sessionmaker,
            app.state.fetcher,
            settings,
            notifier=notifier,
            extraction=app.state.extraction,
        )
        app.state.check_runner = runner
        # Automatic checks; the first look for due monitors happens right away,
        # which also catches up on anything missed while the backend was down.
        scheduler = Scheduler(sessionmaker, runner, settings)
        app.state.scheduler = scheduler
        if settings.scheduler_enabled:
            scheduler.start()
        logger.info("Backend started")
        yield
        # Shutdown: stop checks first (they need the database), then close it.
        await scheduler.stop()
        await runner.close(grace_seconds=min(settings.shutdown_grace_seconds, 5.0))
        await engine.dispose()
        logger.info("Backend stopped")

    # Interactive API docs only outside production, under /api so the
    # Next.js proxy can reach them during development.
    docs_enabled = settings.env != "production"
    app = FastAPI(
        title="ChangeJo API",
        version="0.1.0",
        docs_url="/api/docs" if docs_enabled else None,
        redoc_url=None,
        openapi_url="/api/openapi.json" if docs_enabled else None,
        lifespan=lifespan,
    )
    app.state.settings = settings

    if settings.cors_allowed_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_allowed_origins,
            allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE"],
            allow_headers=["Content-Type"],
        )

    @app.exception_handler(ServiceError)
    async def service_error(request: Request, exc: ServiceError) -> JSONResponse:
        return _error(exc.status_code, exc.message, exc.code)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        # Report which field is wrong and why, without echoing submitted values.
        errors = [
            FieldError(
                field=".".join(str(part) for part in err.get("loc", ()) if part != "body"),
                message=str(err.get("msg", "Invalid value")).removeprefix("Value error, "),
            )
            for err in exc.errors()
        ]
        return _error(422, "Invalid request", "validation_error", errors)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = {404: "not_found", 405: "method_not_allowed"}.get(exc.status_code, "http_error")
        return _error(exc.status_code, str(exc.detail), code)

    @app.exception_handler(Exception)
    async def unhandled_exception(request: Request, exc: Exception) -> JSONResponse:
        # Full details go to the server log; the client gets a generic message
        # with no stack trace, file paths, or configuration values.
        logger.exception("Unhandled error on %s %s", request.method, request.url.path)
        return _error(500, "Internal server error", "internal_error")

    app.include_router(health.router, prefix="/api")
    app.include_router(config.router, prefix="/api")
    app.include_router(monitors.router, prefix="/api")
    app.include_router(history.router, prefix="/api")
    app.include_router(notifications.router, prefix="/api")
    return app
