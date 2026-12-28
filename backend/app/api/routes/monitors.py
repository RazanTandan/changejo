from typing import Annotated

from fastapi import APIRouter, Path, Query, Response, status

from app.api.deps import (
    CheckRunnerDep,
    ExtractionDep,
    FetcherDep,
    SchedulerDep,
    SessionDep,
    SettingsDep,
)
from app.api.routes.history import observation_summary
from app.api.schemas.errors import ErrorResponse
from app.api.schemas.history import (
    ChangeSummary,
    CheckRunOut,
    ObservationSummary,
    Page,
    SettingsVersionOut,
)
from app.api.schemas.monitors import (
    IgnoreRuleOut,
    IgnoreRuleResult,
    MonitorCreate,
    MonitorList,
    MonitorOut,
    MonitorUpdate,
    PreviewRequest,
    PreviewResponse,
    to_rules,
)
from app.db.models import CheckRun, ComparisonConfig, Monitor
from app.services import history
from app.services import monitors as service
from app.services.comparison import ComparisonOptions, options_from_json, validate_options
from app.services.comparison_configs import current_configs
from app.services.extraction_config import validate_config
from app.services.ignore_rules import validate_rules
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

_CURRENT_SETTINGS = {"settings_version", "ignore_rules", "ignore_case"}


def _monitor_out(monitor: Monitor, config: ComparisonConfig | None) -> MonitorOut:
    own = {
        name: getattr(monitor, name)
        for name in MonitorOut.model_fields
        if name not in _CURRENT_SETTINGS
    }
    return MonitorOut(
        **own,
        settings_version=config.version if config is not None else None,
        ignore_rules=[IgnoreRuleOut(**rule) for rule in config.ignore_rules] if config else [],
        ignore_case=options_from_json(config.normalization).ignore_case if config else False,
    )


async def monitor_out(session: SessionDep, monitor: Monitor) -> MonitorOut:
    configs = await current_configs(session, [monitor.id])
    return _monitor_out(monitor, configs.get(monitor.id))


@router.get("", response_model=MonitorList)
async def list_monitors(
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> MonitorList:
    items, total = await service.list_monitors(session, limit=limit, offset=offset)
    configs = await current_configs(session, [m.id for m in items])
    return MonitorList(
        items=[_monitor_out(m, configs.get(m.id)) for m in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.post("", response_model=MonitorOut, status_code=status.HTTP_201_CREATED)
async def create_monitor(
    body: MonitorCreate, session: SessionDep, settings: SettingsDep, scheduler: SchedulerDep
) -> MonitorOut:
    """Save a monitor. Its first successful check becomes the baseline."""
    monitor = await service.create_monitor(
        session,
        name=body.name,
        url=body.url,
        check_interval_seconds=body.check_interval_seconds,
        extraction_mode=body.extraction_mode,
        extraction_expression=body.extraction_expression,
        ignore_rules=to_rules(body.ignore_rules) or (),
        options=ComparisonOptions(ignore_case=body.ignore_case),
        settings=settings,
    )
    scheduler.wake()  # take the baseline now, not at the next poll
    return await monitor_out(session, monitor)


@router.post(
    "/preview",
    response_model=PreviewResponse,
    responses={502: {"model": ErrorResponse, "description": "The website could not be fetched"}},
)
async def preview(
    body: PreviewRequest, fetcher: FetcherDep, extraction: ExtractionDep, settings: SettingsDep
) -> PreviewResponse:
    """Fetch a URL safely and show the text a monitor with these extraction
    settings would compare. Does not save anything.

    An invalid expression or ignore rule is refused before anything is
    fetched (422, ``invalid_expression``).
    """
    config = validate_config(body.extraction_mode, body.extraction_expression)
    rules = validate_rules(config.mode, to_rules(body.ignore_rules) or ())
    options = validate_options(config.mode, ComparisonOptions(ignore_case=body.ignore_case))
    result = await preview_page(
        body.url,
        config,
        rules,
        options,
        fetcher=fetcher,
        extraction=extraction,
        settings=settings,
    )
    text = result.content.text
    compared = result.content.comparison_text
    raw = result.content.raw_text if result.content.raw_text is not None else text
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
        extraction_mode=result.config.mode,
        extraction_expression=result.config.expression,
        match_count=result.content.match_count,
        ignore_rules=[
            IgnoreRuleResult(kind=rule.kind, expression=rule.expression, match_count=count)
            for rule, count in zip(rules, result.content.ignore_counts, strict=True)
        ],
        ignore_case=options.ignore_case,
        comparison_text=None if compared == text else compared[:PREVIEW_TEXT_CHARS],
        comparison_text_length=len(compared),
        raw_text=None if raw == text else raw[:PREVIEW_TEXT_CHARS],
        raw_text_length=len(raw),
        warnings=result.warnings,
    )


@router.get("/{monitor_id}", response_model=MonitorOut)
async def get_monitor(monitor_id: MonitorId, session: SessionDep) -> MonitorOut:
    return await monitor_out(session, await service.get_monitor(session, monitor_id))


@router.patch("/{monitor_id}", response_model=MonitorOut)
async def update_monitor(
    monitor_id: MonitorId,
    body: MonitorUpdate,
    session: SessionDep,
    settings: SettingsDep,
    scheduler: SchedulerDep,
) -> MonitorOut:
    """Edit name, interval, URL, extraction settings and/or ignore rules.

    A URL, extraction settings or ignore rules change starts a new baseline.
    """
    monitor = await service.update_monitor(
        session,
        monitor_id,
        name=body.name,
        url=body.url,
        check_interval_seconds=body.check_interval_seconds,
        extraction_mode=body.extraction_mode,
        extraction_expression=body.extraction_expression,
        ignore_rules=to_rules(body.ignore_rules),
        ignore_case=body.ignore_case,
        settings=settings,
    )
    scheduler.wake()  # a new baseline makes a check due now
    return await monitor_out(session, monitor)


@router.post("/{monitor_id}/pause", response_model=MonitorOut)
async def pause_monitor(monitor_id: MonitorId, session: SessionDep) -> MonitorOut:
    return await monitor_out(session, await service.pause_monitor(session, monitor_id))


@router.post("/{monitor_id}/resume", response_model=MonitorOut)
async def resume_monitor(
    monitor_id: MonitorId, session: SessionDep, scheduler: SchedulerDep
) -> MonitorOut:
    """Resume checks; one runs right away."""
    monitor = await service.resume_monitor(session, monitor_id)
    scheduler.wake()
    return await monitor_out(session, monitor)


@router.delete("/{monitor_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_monitor(monitor_id: MonitorId, session: SessionDep) -> Response:
    """Delete the monitor and all of its check history, observations, and changes."""
    await service.delete_monitor(session, monitor_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- checks and history -------------------------------------------------------

HistoryLimit = Annotated[int, Query(ge=1, le=200)]
HistoryOffset = Annotated[int, Query(ge=0)]


@router.post(
    "/{monitor_id}/check",
    response_model=CheckRunOut,
    responses={409: {"model": ErrorResponse, "description": "Paused, or already being checked"}},
)
async def check_now(
    monitor_id: MonitorId, runner: CheckRunnerDep, session: SessionDep
) -> CheckRunOut:
    """Check the page now and wait for the result.

    A website problem is not an error response: it is a check with status
    ``failed`` and an ``error_code``. The next scheduled check is computed from
    this check's start time.
    """
    run = await runner.run_check(monitor_id)
    [out] = await _check_runs_out(session, [run])
    return out


async def _check_runs_out(session: SessionDep, runs: list[CheckRun]) -> list[CheckRunOut]:
    details = await history.run_details(session, runs)
    out = []
    for run in runs:
        item = CheckRunOut.model_validate(run)
        if (found := details.get(run.id)) is not None:
            item.settings_version = found.settings_version
            item.baseline_reason = found.baseline_reason
        out.append(item)
    return out


@router.get("/{monitor_id}/checks", response_model=Page[CheckRunOut])
async def list_checks(
    monitor_id: MonitorId,
    session: SessionDep,
    limit: HistoryLimit = 50,
    offset: HistoryOffset = 0,
) -> Page[CheckRunOut]:
    """Every check attempt, newest first, including failures."""
    items, total = await history.list_check_runs(session, monitor_id, limit=limit, offset=offset)
    return Page[CheckRunOut](
        items=await _check_runs_out(session, items),
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/{monitor_id}/observations", response_model=Page[ObservationSummary])
async def list_observations(
    monitor_id: MonitorId,
    session: SessionDep,
    limit: HistoryLimit = 50,
    offset: HistoryOffset = 0,
) -> Page[ObservationSummary]:
    """Saved versions of the page text (baselines and changes), newest first.
    Text is not included; fetch one with ``GET /api/observations/{id}``."""
    rows, total = await history.list_observations(session, monitor_id, limit=limit, offset=offset)
    return Page[ObservationSummary](
        items=[observation_summary(row.observation, row.text_length) for row in rows],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/{monitor_id}/changes", response_model=Page[ChangeSummary])
async def list_changes(
    monitor_id: MonitorId,
    session: SessionDep,
    limit: HistoryLimit = 50,
    offset: HistoryOffset = 0,
) -> Page[ChangeSummary]:
    """Detected changes, newest first. The diff is in ``GET /api/changes/{id}``."""
    items, total = await history.list_changes(session, monitor_id, limit=limit, offset=offset)
    return Page[ChangeSummary](
        items=[ChangeSummary.model_validate(event) for event in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/{monitor_id}/settings-versions", response_model=Page[SettingsVersionOut])
async def list_settings_versions(
    monitor_id: MonitorId,
    session: SessionDep,
    limit: HistoryLimit = 50,
    offset: HistoryOffset = 0,
) -> Page[SettingsVersionOut]:
    """The monitor's comparison settings versions, newest (current) first (V3)."""
    rows, total = await history.list_settings_versions(
        session, monitor_id, limit=limit, offset=offset
    )
    return Page[SettingsVersionOut](
        items=[
            SettingsVersionOut(
                version=row.config.version,
                created_at=row.config.created_at,
                extraction_mode=row.config.extraction_mode,
                extraction_expression=row.config.extraction_expression,
                ignore_rules=[IgnoreRuleOut(**rule) for rule in row.config.ignore_rules],
                ignore_case=options_from_json(row.config.normalization).ignore_case,
                saved_versions=row.saved_versions,
            )
            for row in rows
        ],
        total=total,
        limit=limit,
        offset=offset,
    )
