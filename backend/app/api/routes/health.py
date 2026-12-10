import logging

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import text

from app.api.deps import SessionDep

logger = logging.getLogger(__name__)
router = APIRouter(tags=["health"])


class HealthResponse(BaseModel):
    status: str
    database: str


@router.get(
    "/health",
    response_model=HealthResponse,
    responses={503: {"model": HealthResponse, "description": "Database unavailable"}},
)
async def health(session: SessionDep) -> HealthResponse | JSONResponse:
    """Readiness check: the API is up and the database answers queries."""
    try:
        await session.execute(text("SELECT 1"))
    except Exception:
        logger.exception("Health check: database query failed")
        return JSONResponse(
            status_code=503,
            content=HealthResponse(status="error", database="unavailable").model_dump(),
        )
    return HealthResponse(status="ok", database="ok")
