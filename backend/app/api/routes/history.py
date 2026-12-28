"""Single observations and changes, looked up by their own ID.

Lists of a monitor's history live under ``/api/monitors/{id}/...``.
"""

from typing import Annotated

from fastapi import APIRouter, Path

from app.api.deps import SessionDep
from app.api.schemas.errors import ErrorResponse
from app.api.schemas.history import ChangeDetail, JsonDiffOut, ObservationOut, ObservationSummary
from app.api.schemas.monitors import IgnoreRuleResult
from app.db.models import Observation
from app.services import history
from app.services.comparison import options_from_json

router = APIRouter(
    tags=["history"],
    responses={404: {"model": ErrorResponse, "description": "Not found"}},
)

ItemId = Annotated[int, Path(ge=1)]


def observation_summary(observation: Observation, text_length: int) -> ObservationSummary:
    return ObservationSummary(
        id=observation.id,
        monitor_id=observation.monitor_id,
        url_revision=observation.url_revision,
        fetched_at=observation.fetched_at,
        requested_url=observation.requested_url,
        final_url=observation.final_url,
        http_status_code=observation.http_status_code,
        content_type=observation.content_type,
        content_hash=observation.content_hash,
        text_length=text_length,
        text_truncated=observation.text_truncated,
        response_bytes=observation.response_bytes,
        extractor_version=observation.extractor_version,
        extraction_mode=observation.extraction_mode,
        extraction_expression=observation.extraction_expression,
        match_count=observation.match_count,
        settings_version=observation.config.version,
        comparison_format=observation.comparison_format,
    )


def observation_out(observation: Observation) -> ObservationOut:
    summary = observation_summary(observation, len(observation.extracted_text))
    rules = observation.config.ignore_rules
    counts = observation.ignored_counts or [0] * len(rules)
    return ObservationOut(
        **summary.model_dump(),
        extracted_text=observation.extracted_text,
        comparison_text=observation.comparison_text,
        ignore_case=options_from_json(observation.config.normalization).ignore_case,
        ignore_rules=[
            IgnoreRuleResult(kind=rule["kind"], expression=rule["expression"], match_count=count)
            for rule, count in zip(rules, counts, strict=True)
        ],
    )


@router.get("/observations/{observation_id}", response_model=ObservationOut)
async def get_observation(observation_id: ItemId, session: SessionDep) -> ObservationOut:
    """One saved version of a page, with its full extracted text."""
    return observation_out(await history.get_observation(session, observation_id))


@router.get("/changes/{change_id}", response_model=ChangeDetail)
async def get_change(change_id: ItemId, session: SessionDep) -> ChangeDetail:
    """A detected change: the unified diff plus the previous and current text."""
    event = await history.get_change(session, change_id)
    return ChangeDetail(
        id=event.id,
        monitor_id=event.monitor_id,
        created_at=event.created_at,
        previous_observation_id=event.previous_observation_id,
        current_observation_id=event.current_observation_id,
        added_lines=event.added_lines,
        removed_lines=event.removed_lines,
        diff_truncated=event.diff_truncated,
        diff_approximate=event.diff_approximate,
        diff_format=event.diff_format,
        paths_added=event.paths_added,
        paths_removed=event.paths_removed,
        paths_changed=event.paths_changed,
        monitor_name=event.monitor.name,
        monitor_url=event.monitor.url,
        diff_text=event.diff_text,
        json_diff=JsonDiffOut.model_validate(event.json_diff) if event.json_diff else None,
        previous_observation=observation_out(event.previous_observation),
        current_observation=observation_out(event.current_observation),
    )
