"""Monitor lifecycle: create, list, read, edit, pause, resume, delete.

Every function that reads and then writes starts with ``begin_write`` so a
concurrent check cannot interleave with it (see ``app/db/session.py``).

Scheduling policy (``next_check_at`` is the persisted source of truth):

- Create: status ``pending``; first check due immediately.
- Pause: no new checks; ``next_check_at`` cleared.
- Resume: a check is due immediately.
- Interval edit (active monitor): next check = last attempt + new interval,
  but never in the past. If there was no attempt yet, it stays due now.
- URL edit: ``url_revision`` is incremented, so the next successful check
  becomes a new baseline and is never compared with the old page. Old
  history is kept. Status resets to ``pending`` and a check is due now.
"""

from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.db.base import utcnow
from app.db.models import Monitor, MonitorStatus
from app.db.session import begin_write
from app.services.errors import NotFoundError, ValidationFailedError
from app.services.url_policy import InvalidUrlError, normalize_url


def _validate_interval(seconds: int, settings: Settings) -> int:
    low = settings.min_check_interval_seconds
    high = settings.max_check_interval_seconds
    if not low <= seconds <= high:
        raise ValidationFailedError(f"Check interval must be between {low} and {high} seconds")
    return seconds


def _validate_url(raw: str, settings: Settings) -> str:
    try:
        return normalize_url(raw, max_length=settings.max_url_length).url
    except InvalidUrlError as exc:
        raise ValidationFailedError(str(exc)) from exc


async def list_monitors(
    session: AsyncSession, *, limit: int, offset: int
) -> tuple[list[Monitor], int]:
    total = await session.scalar(select(func.count()).select_from(Monitor)) or 0
    result = await session.scalars(
        select(Monitor)
        .order_by(Monitor.created_at.desc(), Monitor.id.desc())
        .limit(limit)
        .offset(offset)
    )
    return list(result), total


async def get_monitor(session: AsyncSession, monitor_id: int) -> Monitor:
    monitor = await session.get(Monitor, monitor_id)
    if monitor is None:
        raise NotFoundError("Monitor not found")
    return monitor


async def create_monitor(
    session: AsyncSession,
    *,
    name: str,
    url: str,
    check_interval_seconds: int,
    settings: Settings,
    now: datetime | None = None,
) -> Monitor:
    now = now or utcnow()
    monitor = Monitor(
        name=name,
        url=_validate_url(url, settings),
        url_revision=1,
        check_interval_seconds=_validate_interval(check_interval_seconds, settings),
        is_active=True,
        created_at=now,
        updated_at=now,
        next_check_at=now,
        last_status=MonitorStatus.PENDING,
    )
    session.add(monitor)
    await session.commit()
    return monitor


async def update_monitor(
    session: AsyncSession,
    monitor_id: int,
    *,
    name: str | None = None,
    url: str | None = None,
    check_interval_seconds: int | None = None,
    settings: Settings,
    now: datetime | None = None,
) -> Monitor:
    now = now or utcnow()
    await begin_write(session)
    monitor = await get_monitor(session, monitor_id)

    # Validate everything before changing anything.
    new_url = _validate_url(url, settings) if url is not None else None
    if check_interval_seconds is not None:
        _validate_interval(check_interval_seconds, settings)

    if name is not None:
        monitor.name = name

    url_changed = new_url is not None and new_url != monitor.url
    if new_url is not None and url_changed:
        monitor.url = new_url
        monitor.url_revision += 1
        monitor.last_status = MonitorStatus.PENDING
        monitor.last_error = None
        monitor.last_success_at = None
        if monitor.is_active:
            monitor.next_check_at = now  # new baseline: check right away

    if check_interval_seconds is not None:
        monitor.check_interval_seconds = check_interval_seconds
        # A URL change already scheduled an immediate check; don't push it back.
        if monitor.is_active and not url_changed and monitor.last_attempt_at is not None:
            monitor.next_check_at = max(
                now, monitor.last_attempt_at + timedelta(seconds=check_interval_seconds)
            )

    monitor.updated_at = now
    await session.commit()
    return monitor


async def pause_monitor(
    session: AsyncSession, monitor_id: int, *, now: datetime | None = None
) -> Monitor:
    await begin_write(session)
    monitor = await get_monitor(session, monitor_id)
    if monitor.is_active:
        monitor.is_active = False
        monitor.next_check_at = None
        monitor.updated_at = now or utcnow()
        await session.commit()
    return monitor


async def resume_monitor(
    session: AsyncSession, monitor_id: int, *, now: datetime | None = None
) -> Monitor:
    now = now or utcnow()
    await begin_write(session)
    monitor = await get_monitor(session, monitor_id)
    if not monitor.is_active:
        monitor.is_active = True
        monitor.next_check_at = now
        monitor.updated_at = now
        await session.commit()
    return monitor


async def delete_monitor(session: AsyncSession, monitor_id: int) -> None:
    """Delete a monitor and (via ON DELETE CASCADE) all of its history."""
    await begin_write(session)
    monitor = await get_monitor(session, monitor_id)
    await session.delete(monitor)
    await session.commit()
