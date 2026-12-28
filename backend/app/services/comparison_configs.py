"""Versions of a monitor's comparison settings (V3).

Each version is an immutable ``comparison_configs`` row: the extraction
settings (mode and expression), the ignore rules and the comparison options.
The newest version is the monitor's current one:

- creating a monitor creates version 1;
- an edit of the extraction settings adds the next version (and, as in V2,
  starts a new baseline); a URL, name or interval edit keeps the version;
- every saved text records the version it was made with, and a check only
  compares texts made with the same version.

All writers call these functions inside the caller's write transaction
(``begin_write``), so two edits can't both create "version 3".
"""

import logging
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ComparisonConfig, Monitor

logger = logging.getLogger(__name__)


async def latest_config(session: AsyncSession, monitor_id: int) -> ComparisonConfig | None:
    return await session.scalar(
        select(ComparisonConfig)
        .where(ComparisonConfig.monitor_id == monitor_id)
        .order_by(ComparisonConfig.version.desc())
        .limit(1)
    )


async def add_config_version(
    session: AsyncSession, monitor: Monitor, now: datetime
) -> ComparisonConfig:
    """Record the monitor's current settings as its next version.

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
        ignore_rules=[],
        normalization={},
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
    settings: the next check then starts a new baseline.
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
