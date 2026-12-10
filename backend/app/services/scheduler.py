"""Automatic checks: find monitors that are due and check them.

Source of truth: ``Monitor.next_check_at`` in the database. APScheduler is
only an alarm clock that wakes ``tick`` every ``scheduler_poll_interval_seconds``;
no schedule is kept in memory. So after a restart nothing is lost: the first
tick (right at startup) finds every monitor that became due while the backend
was down.

Each tick:
1. Asks the database for active monitors with ``next_check_at <= now``,
   most overdue first.
2. Starts a check for each, up to ``max_concurrent_checks`` at a time. A
   monitor already being checked is skipped (``CheckRunner`` guarantees no
   overlap). Checks run as background tasks, so a slow website never delays
   the next tick.

Missed schedules are coalesced: an overdue monitor gets one check, and its
next one is a full interval later (see ``app/services/checks.py``).

``wake()`` runs a tick right away; the API calls it when a monitor becomes due
immediately (created, resumed, URL changed) so the baseline doesn't wait for
the next poll.

Shutdown: no new checks start; running ones get ``shutdown_grace_seconds`` to
finish, then are cancelled. A cancelled check is recorded as ``interrupted``
and its monitor stays due, so it is checked again after the restart.

V1 runs exactly one backend process. Two processes would each run this
scheduler (the in-memory overlap guard is per process).
"""

import asyncio
import functools
import logging
from collections.abc import Callable
from datetime import UTC, datetime

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.db.base import utcnow
from app.db.models import Monitor
from app.services.checks import CheckInProgressError, CheckRunner, MonitorPausedError
from app.services.errors import NotFoundError

logger = logging.getLogger(__name__)

_JOB_ID = "due-checks"


async def due_monitor_ids(session: AsyncSession, *, now: datetime, limit: int) -> list[int]:
    """Active monitors whose next check time has come, most overdue first."""
    result = await session.scalars(
        select(Monitor.id)
        .where(
            Monitor.is_active.is_(True),
            Monitor.next_check_at.is_not(None),
            Monitor.next_check_at <= now,
        )
        .order_by(Monitor.next_check_at, Monitor.id)
        .limit(limit)
    )
    return list(result)


class Scheduler:
    def __init__(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        runner: CheckRunner,
        settings: Settings,
        *,
        clock: Callable[[], datetime] = utcnow,
    ) -> None:
        self._sessionmaker = sessionmaker
        self._runner = runner
        self._settings = settings
        self._clock = clock
        self._tasks: dict[int, asyncio.Task[None]] = {}  # monitor ID -> running check
        self._aps: AsyncIOScheduler | None = None
        self._stopping = False

    @property
    def running_checks(self) -> int:
        return len(self._tasks)

    def start(self) -> None:
        """Start polling. The first tick runs immediately (restart recovery)."""
        aps = AsyncIOScheduler(timezone=UTC)
        aps.add_job(
            self.tick,
            "interval",
            seconds=self._settings.scheduler_poll_interval_seconds,
            id=_JOB_ID,
            next_run_time=datetime.now(UTC),
            max_instances=1,  # never two ticks at once
            coalesce=True,  # a delayed tick runs once, not once per missed interval
            misfire_grace_time=None,  # a late tick still runs
        )
        aps.start()
        self._aps = aps
        logger.info(
            "Scheduler started (every %ss, up to %s checks at once)",
            self._settings.scheduler_poll_interval_seconds,
            self._settings.max_concurrent_checks,
        )

    def wake(self) -> None:
        """Look for due monitors now instead of at the next poll."""
        if self._aps is not None and not self._stopping:
            self._aps.modify_job(_JOB_ID, next_run_time=datetime.now(UTC))

    async def tick(self) -> None:
        """Start checks for due monitors (does not wait for them to finish)."""
        if self._stopping:
            return
        free = self._settings.max_concurrent_checks - len(self._tasks)
        if free <= 0:
            return
        try:
            async with self._sessionmaker() as session:
                # Ask for extra rows: monitors already being checked (by the
                # scheduler or by "check now") are skipped below.
                busy = len(self._tasks) + self._runner.running_count
                candidates = await due_monitor_ids(session, now=self._clock(), limit=free + busy)
        except Exception:
            logger.exception("Scheduler could not query due monitors")
            return
        # Recount after the query: other ticks or finished checks may have
        # changed the number of running checks while we waited for the database.
        free = self._settings.max_concurrent_checks - len(self._tasks)
        for monitor_id in candidates:
            if free <= 0 or self._stopping:
                break
            if monitor_id in self._tasks or self._runner.is_running(monitor_id):
                continue  # already being checked (scheduled or "check now")
            task = asyncio.create_task(self._check(monitor_id), name=f"check-{monitor_id}")
            self._tasks[monitor_id] = task
            task.add_done_callback(functools.partial(self._forget, monitor_id))
            free -= 1

    def _forget(self, monitor_id: int, _task: asyncio.Task[None]) -> None:
        self._tasks.pop(monitor_id, None)

    async def _check(self, monitor_id: int) -> None:
        try:
            run = await self._runner.run_check(monitor_id)
            logger.info("Checked monitor %s: %s", monitor_id, run.status)
        except CheckInProgressError, MonitorPausedError, NotFoundError:
            # Raced with "check now", pause, or delete since the query. Fine.
            pass
        except asyncio.CancelledError:
            raise
        except Exception:
            # The runner records website problems itself; this is a bug or a
            # database outage. Log it and keep the scheduler alive.
            logger.exception("Scheduled check of monitor %s failed", monitor_id)

    async def stop(self) -> None:
        """Stop starting checks; give running ones a grace period; cancel the rest."""
        self._stopping = True
        if self._aps is not None:
            self._aps.shutdown(wait=False)
            self._aps = None
        tasks = list(self._tasks.values())
        if not tasks:
            return
        logger.info("Waiting for %d running check(s) to finish", len(tasks))
        _done, pending = await asyncio.wait(tasks, timeout=self._settings.shutdown_grace_seconds)
        for task in pending:
            task.cancel()
        if pending:
            logger.warning("Stopped %d check(s) that did not finish in time", len(pending))
            await asyncio.gather(*pending, return_exceptions=True)
