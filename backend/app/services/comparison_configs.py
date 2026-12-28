"""Versions of a monitor's comparison settings (V3).

Each version is an immutable ``comparison_configs`` row: the extraction
settings (mode and expression), the ignore rules and the comparison options.
The newest version is the monitor's current one:

- creating a monitor creates version 1;
- an edit of the extraction settings or the ignore rules adds the next
  version (and starts a new baseline); a URL, name or interval edit keeps it;
- every saved text records the version it was made with, and a check only
  compares texts made with the same version.

All writers call these functions inside the caller's write transaction
(``begin_write``), so two edits can't both create "version 3".
"""

import logging
from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ComparisonConfig, Monitor
from app.services.comparison import NO_OPTIONS, ComparisonOptions, options_to_json
from app.services.ignore_rules import Rules, rules_to_json

logger = logging.getLogger(__name__)


async def latest_config(session: AsyncSession, monitor_id: int) -> ComparisonConfig | None:
    return await session.scalar(
        select(ComparisonConfig)
        .where(ComparisonConfig.monitor_id == monitor_id)
        .order_by(ComparisonConfig.version.desc())
        .limit(1)
    )


async def current_configs(
    session: AsyncSession, monitor_ids: Sequence[int]
) -> dict[int, ComparisonConfig]:
    """The newest version of each monitor (one query), by monitor ID."""
    if not monitor_ids:
        return {}
    newest = (
        select(ComparisonConfig.monitor_id, func.max(ComparisonConfig.version).label("version"))
        .where(ComparisonConfig.monitor_id.in_(monitor_ids))
        .group_by(ComparisonConfig.monitor_id)
        .subquery()
    )
    rows = await session.scalars(
        select(ComparisonConfig).join(
            newest,
            (ComparisonConfig.monitor_id == newest.c.monitor_id)
            & (ComparisonConfig.version == newest.c.version),
        )
    )
    return {config.monitor_id: config for config in rows}


async def add_config_version(
    session: AsyncSession,
    monitor: Monitor,
    now: datetime,
    ignore_rules: Rules = (),
    options: ComparisonOptions = NO_OPTIONS,
) -> ComparisonConfig:
    """Record the monitor's current extraction settings, with ``ignore_rules``
    and the comparison ``options`` (both already validated for them), as its
    next version.

    The monitor must have been flushed (it needs its ID).
    """
    highest = await session.scalar(
        select(func.max(ComparisonConfig.version)).where(ComparisonConfig.monitor_id == monitor.id)
    )
    config = ComparisonConfig(
        monitor_id=monitor.id,
        version=(highest or 0) + 1,
        extraction_mode=monitor.extraction_mode,
        extraction_expression=monitor.extraction_expression,
        ignore_rules=rules_to_json(ignore_rules),
        normalization=options_to_json(options),
        created_at=now,
    )
    session.add(config)
    await session.flush()  # assigns config.id
    return config


async def current_config(
    session: AsyncSession, monitor: Monitor, now: datetime
) -> ComparisonConfig:
    """The settings version a check of ``monitor`` uses now.

    Normally the newest version. If there is none, or its extraction settings
    are not the monitor's (which only a bug or a hand-edited database can
    cause), a new version is recorded rather than comparing with the wrong
    settings: the next check then starts a new baseline. It has no ignore
    rules and no options (the old ones may not suit the settings): nothing is
    hidden.
    """
    config = await latest_config(session, monitor.id)
    if config is not None and (
        config.extraction_mode == monitor.extraction_mode
        and config.extraction_expression == monitor.extraction_expression
    ):
        return config
    if config is not None:
        logger.warning(
            "Monitor %s: settings version %s does not match the monitor's settings; "
            "recording a new version",
            monitor.id,
            config.version,
        )
    return await add_config_version(session, monitor, now)
