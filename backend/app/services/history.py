"""Read-only queries for a monitor's history: check runs, observations, changes.

Lists are newest first and paginated. Lists never load large text columns
(page text, diffs); those are returned only by the single-item lookups.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

from sqlalchemy import ColumnElement, Row, and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer, selectinload

from app.db.base import Base
from app.db.models import ChangeEvent, CheckRun, CheckRunStatus, ComparisonConfig, Observation
from app.services.errors import NotFoundError
from app.services.monitors import get_monitor


@dataclass(frozen=True)
class ObservationRow:
    observation: Observation  # ``extracted_text`` is not loaded
    text_length: int


async def list_check_runs(
    session: AsyncSession, monitor_id: int, *, limit: int, offset: int
) -> tuple[list[CheckRun], int]:
    await get_monitor(session, monitor_id)
    total = await _count(session, CheckRun.monitor_id == monitor_id, CheckRun)
    runs = await session.scalars(
        select(CheckRun)
        .where(CheckRun.monitor_id == monitor_id)
        .order_by(CheckRun.started_at.desc(), CheckRun.id.desc())
        .limit(limit)
        .offset(offset)
    )
    return list(runs), total


# Why a check saved a new baseline instead of comparing (V3): the saved
# version before it was made from another URL, other settings, or by other
# text rules (an update of ChangeJo), or there was none.
BaselineReason = Literal["first_check", "new_url", "new_settings", "new_text_rules"]


@dataclass(frozen=True)
class RunDetails:
    settings_version: int | None  # of the text the check saved or confirmed
    baseline_reason: BaselineReason | None  # baselines only


_VERSION_COLUMNS = (
    Observation.id,
    Observation.monitor_id,
    Observation.fetched_at,
    Observation.requested_url,
    Observation.url_revision,
    Observation.config_id,
    Observation.extractor_version,
    Observation.comparison_format,
    ComparisonConfig.version,
)


async def run_details(session: AsyncSession, runs: Sequence[CheckRun]) -> dict[int, RunDetails]:
    """Settings version and baseline reason of each run, by run ID.

    A check compares only with the newest saved version of the same URL
    revision, and editing the URL or the settings starts a new revision, so
    the saved version just before a baseline says exactly why it was one.
    One query for the page, plus one small query per baseline (baselines are
    rare: the first check and after edits).
    """
    ids = {run.observation_id for run in runs if run.observation_id is not None}
    if not ids:
        return {}
    rows = await session.execute(
        select(*_VERSION_COLUMNS)
        .join(ComparisonConfig, ComparisonConfig.id == Observation.config_id)
        .where(Observation.id.in_(ids))
    )
    saved = {row.id: row for row in rows}
    details: dict[int, RunDetails] = {}
    for run in runs:
        row = saved.get(run.observation_id) if run.observation_id is not None else None
        if row is None:
            continue
        reason = None
        if run.status == CheckRunStatus.BASELINE:
            before = (
                await session.execute(
                    select(*_VERSION_COLUMNS)
                    .join(ComparisonConfig, ComparisonConfig.id == Observation.config_id)
                    .where(
                        Observation.monitor_id == row.monitor_id,
                        or_(
                            Observation.fetched_at < row.fetched_at,
                            and_(Observation.fetched_at == row.fetched_at, Observation.id < row.id),
                        ),
                    )
                    .order_by(Observation.fetched_at.desc(), Observation.id.desc())
                    .limit(1)
                )
            ).first()
            reason = _baseline_reason(row, before)
        details[run.id] = RunDetails(row.version, reason)
    return details


def _baseline_reason(
    row: Row[*tuple[Any, ...]], before: Row[*tuple[Any, ...]] | None
) -> BaselineReason | None:
    if before is None:
        return "first_check"
    if before.requested_url != row.requested_url:
        return "new_url"
    if before.config_id != row.config_id:
        return "new_settings"
    if (before.extractor_version, before.comparison_format) != (
        row.extractor_version,
        row.comparison_format,
    ):
        return "new_text_rules"
    if before.url_revision != row.url_revision:
        return "new_url"  # changed to another URL and back before it was checked
    return None


@dataclass(frozen=True)
class SettingsVersionRow:
    config: ComparisonConfig
    saved_versions: int  # saved texts made with these settings


async def list_settings_versions(
    session: AsyncSession, monitor_id: int, *, limit: int, offset: int
) -> tuple[list[SettingsVersionRow], int]:
    await get_monitor(session, monitor_id)
    total = await _count(session, ComparisonConfig.monitor_id == monitor_id, ComparisonConfig)
    used = (
        select(func.count())
        .select_from(Observation)
        .where(Observation.config_id == ComparisonConfig.id)
        .scalar_subquery()
    )
    rows = await session.execute(
        select(ComparisonConfig, used)
        .where(ComparisonConfig.monitor_id == monitor_id)
        .order_by(ComparisonConfig.version.desc())
        .limit(limit)
        .offset(offset)
    )
    return [SettingsVersionRow(config, count or 0) for config, count in rows], total


async def list_observations(
    session: AsyncSession, monitor_id: int, *, limit: int, offset: int
) -> tuple[list[ObservationRow], int]:
    await get_monitor(session, monitor_id)
    total = await _count(session, Observation.monitor_id == monitor_id, Observation)
    rows = await session.execute(
        select(Observation, func.length(Observation.extracted_text))
        .options(defer(Observation.extracted_text))
        .where(Observation.monitor_id == monitor_id)
        .order_by(Observation.fetched_at.desc(), Observation.id.desc())
        .limit(limit)
        .offset(offset)
    )
    return [ObservationRow(obs, length or 0) for obs, length in rows], total


async def get_observation(session: AsyncSession, observation_id: int) -> Observation:
    observation = await session.get(Observation, observation_id)
    if observation is None:
        raise NotFoundError("Observation not found")
    return observation


async def list_changes(
    session: AsyncSession, monitor_id: int, *, limit: int, offset: int
) -> tuple[list[ChangeEvent], int]:
    await get_monitor(session, monitor_id)
    total = await _count(session, ChangeEvent.monitor_id == monitor_id, ChangeEvent)
    events = await session.scalars(
        select(ChangeEvent)
        .options(defer(ChangeEvent.diff_text))
        .where(ChangeEvent.monitor_id == monitor_id)
        .order_by(ChangeEvent.created_at.desc(), ChangeEvent.id.desc())
        .limit(limit)
        .offset(offset)
    )
    return list(events), total


async def get_change(session: AsyncSession, change_id: int) -> ChangeEvent:
    event = await session.scalar(
        select(ChangeEvent)
        .options(
            selectinload(ChangeEvent.monitor),
            selectinload(ChangeEvent.previous_observation),
            selectinload(ChangeEvent.current_observation),
        )
        .where(ChangeEvent.id == change_id)
    )
    if event is None:
        raise NotFoundError("Change not found")
    return event


async def _count(session: AsyncSession, condition: ColumnElement[bool], model: type[Base]) -> int:
    total = await session.scalar(select(func.count()).select_from(model).where(condition))
    return total or 0
