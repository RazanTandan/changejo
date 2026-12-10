from typing import Annotated

from fastapi import APIRouter, Path, Query, Response, status

from app.api.deps import SessionDep, SettingsDep
from app.api.schemas.errors import ErrorResponse
from app.api.schemas.monitors import MonitorCreate, MonitorList, MonitorOut, MonitorUpdate
from app.services import monitors as service

router = APIRouter(
    prefix="/monitors",
    tags=["monitors"],
    responses={
        404: {"model": ErrorResponse, "description": "Monitor not found"},
        422: {"model": ErrorResponse, "description": "Invalid input"},
    },
)

MonitorId = Annotated[int, Path(ge=1)]


@router.get("", response_model=MonitorList)
async def list_monitors(
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> MonitorList:
    items, total = await service.list_monitors(session, limit=limit, offset=offset)
    return MonitorList(
        items=[MonitorOut.model_validate(m) for m in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.post("", response_model=MonitorOut, status_code=status.HTTP_201_CREATED)
async def create_monitor(
    body: MonitorCreate, session: SessionDep, settings: SettingsDep
) -> MonitorOut:
    """Save a monitor. Its first successful check becomes the baseline."""
    monitor = await service.create_monitor(
        session,
        name=body.name,
        url=body.url,
        check_interval_seconds=body.check_interval_seconds,
        settings=settings,
    )
    return MonitorOut.model_validate(monitor)


@router.get("/{monitor_id}", response_model=MonitorOut)
async def get_monitor(monitor_id: MonitorId, session: SessionDep) -> MonitorOut:
    return MonitorOut.model_validate(await service.get_monitor(session, monitor_id))


@router.patch("/{monitor_id}", response_model=MonitorOut)
async def update_monitor(
    monitor_id: MonitorId, body: MonitorUpdate, session: SessionDep, settings: SettingsDep
) -> MonitorOut:
    """Edit name, interval, and/or URL. A URL change starts a new baseline."""
    monitor = await service.update_monitor(
        session,
        monitor_id,
        name=body.name,
        url=body.url,
        check_interval_seconds=body.check_interval_seconds,
        settings=settings,
    )
    return MonitorOut.model_validate(monitor)


@router.post("/{monitor_id}/pause", response_model=MonitorOut)
async def pause_monitor(monitor_id: MonitorId, session: SessionDep) -> MonitorOut:
    return MonitorOut.model_validate(await service.pause_monitor(session, monitor_id))


@router.post("/{monitor_id}/resume", response_model=MonitorOut)
async def resume_monitor(monitor_id: MonitorId, session: SessionDep) -> MonitorOut:
    return MonitorOut.model_validate(await service.resume_monitor(session, monitor_id))


@router.delete("/{monitor_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_monitor(monitor_id: MonitorId, session: SessionDep) -> Response:
    """Delete the monitor and all of its check history, observations, and changes."""
    await service.delete_monitor(session, monitor_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
