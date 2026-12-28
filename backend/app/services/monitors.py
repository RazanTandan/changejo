"""Monitor lifecycle: create, list, read, edit, pause, resume, delete.

Every function that reads and then writes starts with ``begin_write`` so a
concurrent check cannot interleave with it (see ``app/db/session.py``).

Scheduling policy (``next_check_at`` is the persisted source of truth):

- Create: status ``pending``; first check due immediately.
- Pause: no new checks; ``next_check_at`` cleared, and so is a pending retry.
- Resume: a check is due immediately.
- Interval edit (active monitor): next check = last attempt + new interval,
  but never in the past (a pending retry is dropped). If there was no attempt
  yet, it stays due now.
- URL edit, extraction settings edit or ignore rules edit (what is compared
  changes):
  ``url_revision`` is incremented, so the next successful check becomes a new
  baseline and is never compared with the old text. Old history is kept.
  Status resets to ``pending`` and a check is due now. Retry state and the
  stored ETag / Last-Modified are cleared: they belonged to the old settings.

Extraction settings (``services/extraction_config.py``): the mode defaults to
the whole page. Changing the mode to one that needs an expression requires the
expression in the same request; changing to the whole page clears it.

Settings versions (V3, ``services/comparison_configs.py``): creating a monitor
records version 1 of its comparison settings; each edit of the extraction
settings or the ignore rules (``services/ignore_rules.py``) records the next
version and starts a new baseline, like a URL edit. So does an edit of the
comparison options (``services/comparison.py``, e.g. ignore letter case).
Rules and options are checked against the new extraction settings: switching
between HTML and JSON with rules of the other kind, or with an HTML-only
option, is refused unless the same edit replaces or turns them off.
"""

from collections.abc import Sequence
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.db.base import utcnow
from app.db.models import ExtractionMode, Monitor, MonitorStatus
from app.db.session import begin_write
from app.services.comparison import (
    NO_OPTIONS,
    ComparisonOptions,
    options_from_json,
    validate_options,
)
from app.services.comparison_configs import add_config_version, latest_config
from app.services.errors import NotFoundError, ValidationFailedError
from app.services.extraction_config import (
    ExtractionConfig,
    label,
    needs_expression,
    validate_config,
)
from app.services.ignore_rules import IgnoreRule, rules_from_json, validate_rules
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
    extraction_mode: ExtractionMode = ExtractionMode.HTML_FULL_PAGE,
    extraction_expression: str | None = None,
    ignore_rules: Sequence[IgnoreRule] = (),
    options: ComparisonOptions = NO_OPTIONS,
    now: datetime | None = None,
) -> Monitor:
    now = now or utcnow()
    config = validate_config(extraction_mode, extraction_expression)
    rules = validate_rules(config.mode, ignore_rules)
    options = validate_options(config.mode, options)
    monitor = Monitor(
        name=name,
        url=_validate_url(url, settings),
        url_revision=1,
        extraction_mode=config.mode,
        extraction_expression=config.expression,
        check_interval_seconds=_validate_interval(check_interval_seconds, settings),
        is_active=True,
        created_at=now,
        updated_at=now,
        next_check_at=now,
        last_status=MonitorStatus.PENDING,
    )
    session.add(monitor)
    await session.flush()  # assigns monitor.id
    await add_config_version(session, monitor, now, rules, options)
    await session.commit()
    return monitor


async def update_monitor(
    session: AsyncSession,
    monitor_id: int,
    *,
    name: str | None = None,
    url: str | None = None,
    check_interval_seconds: int | None = None,
    extraction_mode: ExtractionMode | None = None,
    extraction_expression: str | None = None,
    ignore_rules: Sequence[IgnoreRule] | None = None,
    ignore_case: bool | None = None,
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
    current = ExtractionConfig(monitor.extraction_mode, monitor.extraction_expression)
    config = _new_extraction_config(current, extraction_mode, extraction_expression)
    latest = await latest_config(session, monitor.id)
    current_rules = rules_from_json(latest.ignore_rules) if latest is not None else ()
    rules = validate_rules(config.mode, current_rules if ignore_rules is None else ignore_rules)
    current_options = options_from_json(latest.normalization) if latest is not None else NO_OPTIONS
    options = validate_options(
        config.mode,
        current_options if ignore_case is None else ComparisonOptions(ignore_case=ignore_case),
    )

    if name is not None:
        monitor.name = name

    url_changed = new_url is not None and new_url != monitor.url
    if new_url is not None and url_changed:
        monitor.url = new_url
    config_changed = config != current
    compared_changed = rules != current_rules or options != current_options
    if config_changed:
        monitor.extraction_mode = config.mode
        monitor.extraction_expression = config.expression
    if config_changed or compared_changed:
        await add_config_version(session, monitor, now, rules, options)
    new_baseline = url_changed or config_changed or compared_changed
    if new_baseline:
        _start_new_baseline(monitor, now)

    if check_interval_seconds is not None:
        monitor.check_interval_seconds = check_interval_seconds
        # A new baseline already scheduled an immediate check; don't push it back.
        if monitor.is_active and not new_baseline and monitor.last_attempt_at is not None:
            monitor.next_check_at = max(
                now, monitor.last_attempt_at + timedelta(seconds=check_interval_seconds)
            )
            monitor.retry_attempt = 0

    monitor.updated_at = now
    await session.commit()
    return monitor


def _new_extraction_config(
    current: ExtractionConfig, mode: ExtractionMode | None, expression: str | None
) -> ExtractionConfig:
    """The settings after an edit (validated). Nothing sent: unchanged."""
    if mode is None and expression is None:
        return current
    new_mode = mode if mode is not None else current.mode
    if expression is None and needs_expression(new_mode):
        if new_mode != current.mode:
            # The old expression was written for another mode: never reuse it.
            raise ValidationFailedError(f"“{label(new_mode)}” needs an expression")
        expression = current.expression
    return validate_config(new_mode, expression)


def _start_new_baseline(monitor: Monitor, now: datetime) -> None:
    """What is compared changed: the next successful check is a new baseline."""
    monitor.url_revision += 1
    monitor.last_status = MonitorStatus.PENDING
    monitor.last_error = None
    monitor.last_success_at = None
    monitor.retry_attempt = 0
    monitor.http_etag = monitor.http_last_modified = monitor.http_validators_url = None
    if monitor.is_active:
        monitor.next_check_at = now  # new baseline: check right away


async def pause_monitor(
    session: AsyncSession, monitor_id: int, *, now: datetime | None = None
) -> Monitor:
    await begin_write(session)
    monitor = await get_monitor(session, monitor_id)
    if monitor.is_active:
        monitor.is_active = False
        monitor.next_check_at = None
        monitor.retry_attempt = 0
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
