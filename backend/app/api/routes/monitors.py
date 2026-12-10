from typing import Annotated

from fastapi import APIRouter, Path, Query, Response, status

from app.api.deps import FetcherDep, SessionDep, SettingsDep
from app.api.schemas.errors import ErrorResponse
from app.api.schemas.monitors import (
    MonitorCreate,
    MonitorList,
    MonitorOut,
    MonitorUpdate,
    PreviewRequest,
    PreviewResponse,
)
from app.services import monitors as service
from app.services.preview import preview_page

# The preview response shows at most this much text (the browser does not
# need megabytes; the full text is what a monitor stores).
PREVIEW_TEXT_CHARS = 20_000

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


@router.post(
    "/preview",
    response_model=PreviewResponse,
    responses={502: {"model": ErrorResponse, "description": "The website could not be fetched"}},
)
async def preview(
    body: PreviewRequest, fetcher: FetcherDep, settings: SettingsDep
) -> PreviewResponse:
    """Fetch a URL safely and show its extracted text. Does not save anything."""
    result = await preview_page(body.url, fetcher=fetcher, settings=settings)
    text = result.content.text
    return PreviewResponse(
        requested_url=result.fetch.requested_url,
        final_url=result.fetch.final_url,
        redirect_count=result.fetch.redirect_count,
        status_code=result.fetch.status_code,
        content_type=result.fetch.content_type,
        title=result.content.title,
        text=text[:PREVIEW_TEXT_CHARS],
        text_length=len(text),
        text_preview_truncated=len(text) > PREVIEW_TEXT_CHARS,
        text_truncated_by_limit=result.content.truncated,
        content_hash=result.content.content_hash,
        warnings=result.warnings,
    )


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
