"""Read-only queries for a monitor's history: check runs, observations, changes.

Lists are newest first and paginated. Lists never load large text columns
(page text, diffs); those are returned only by the single-item lookups.
"""

from dataclasses import dataclass

from sqlalchemy import ColumnElement, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer, selectinload

from app.db.base import Base
from app.db.models import ChangeEvent, CheckRun, Observation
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
