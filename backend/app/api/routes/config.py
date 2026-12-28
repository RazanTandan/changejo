"""Non-secret settings the dashboard needs to build its forms and notices."""

from fastapi import APIRouter
from pydantic import BaseModel

from app.api.deps import SettingsDep
from app.db.models import ExtractionMode
from app.services.extraction_config import AVAILABLE_MODES
from app.services.retry_policy import MAX_RETRIES

router = APIRouter(tags=["config"])


class PublicConfig(BaseModel):
    min_check_interval_seconds: int
    max_check_interval_seconds: int
    scheduler_enabled: bool
    scheduler_poll_interval_seconds: int
    # The extraction modes this version supports, in a stable order.
    extraction_modes: list[ExtractionMode]
    extraction_timeout_seconds: float
    extraction_max_matches: int
    # Retries of one scheduled check after temporary failures (V2).
    max_retries: int
    fetch_host_spacing_seconds: float


@router.get("/config", response_model=PublicConfig)
async def get_config(settings: SettingsDep) -> PublicConfig:
    """Interval limits and whether automatic checks are on. Contains no secrets."""
    return PublicConfig(
        min_check_interval_seconds=settings.min_check_interval_seconds,
        max_check_interval_seconds=settings.max_check_interval_seconds,
        scheduler_enabled=settings.scheduler_enabled,
        scheduler_poll_interval_seconds=settings.scheduler_poll_interval_seconds,
        extraction_modes=[mode for mode in ExtractionMode if mode in AVAILABLE_MODES],
        extraction_timeout_seconds=settings.extraction_timeout_seconds,
        extraction_max_matches=settings.extraction_max_matches,
        max_retries=MAX_RETRIES,
        fetch_host_spacing_seconds=settings.fetch_host_spacing_seconds,
    )
