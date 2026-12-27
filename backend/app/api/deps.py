"""Shared FastAPI dependencies."""

from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.db.session import get_session
from app.services.checks import CheckRunner
from app.services.extraction_runner import ExtractionRunner
from app.services.notifications import TelegramNotifier
from app.services.safe_fetcher import SafeFetcher
from app.services.scheduler import Scheduler


def get_app_settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def get_fetcher(request: Request) -> SafeFetcher:
    fetcher: SafeFetcher = request.app.state.fetcher
    return fetcher


def get_extraction(request: Request) -> ExtractionRunner:
    extraction: ExtractionRunner = request.app.state.extraction
    return extraction


def get_check_runner(request: Request) -> CheckRunner:
    runner: CheckRunner = request.app.state.check_runner
    return runner


def get_notifier(request: Request) -> TelegramNotifier | None:
    notifier: TelegramNotifier | None = request.app.state.notifier
    return notifier


def get_scheduler(request: Request) -> Scheduler:
    scheduler: Scheduler = request.app.state.scheduler
    return scheduler


SessionDep = Annotated[AsyncSession, Depends(get_session)]
FetcherDep = Annotated[SafeFetcher, Depends(get_fetcher)]
SettingsDep = Annotated[Settings, Depends(get_app_settings)]
ExtractionDep = Annotated[ExtractionRunner, Depends(get_extraction)]
CheckRunnerDep = Annotated[CheckRunner, Depends(get_check_runner)]
SchedulerDep = Annotated[Scheduler, Depends(get_scheduler)]
NotifierDep = Annotated[TelegramNotifier | None, Depends(get_notifier)]
