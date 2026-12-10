"""Non-secret settings the dashboard needs to build its forms and notices."""

from fastapi import APIRouter
from pydantic import BaseModel

from app.api.deps import SettingsDep

router = APIRouter(tags=["config"])


class PublicConfig(BaseModel):
    min_check_interval_seconds: int
    max_check_interval_seconds: int
    scheduler_enabled: bool
    scheduler_poll_interval_seconds: int


@router.get("/config", response_model=PublicConfig)
async def get_config(settings: SettingsDep) -> PublicConfig:
    """Interval limits and whether automatic checks are on. Contains no secrets."""
    return PublicConfig(
        min_check_interval_seconds=settings.min_check_interval_seconds,
        max_check_interval_seconds=settings.max_check_interval_seconds,
        scheduler_enabled=settings.scheduler_enabled,
        scheduler_poll_interval_seconds=settings.scheduler_poll_interval_seconds,
    )
