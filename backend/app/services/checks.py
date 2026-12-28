"""Run one check of one monitor and save the result.

A check goes through these steps:

1. Start (short write transaction): confirm the monitor exists and is active,
   create a CheckRun with status ``running``, and record ``last_attempt_at``.
2. Fetch and process the page with *no* database transaction open (a slow
   website must never block the database).
3. Compare with the latest successful observation for the monitor's current
   URL and extraction settings (``url_revision``):
   - none yet (or the extraction rules or settings differ): ``baseline``;
   - same SHA-256 hash: ``unchanged``;
   - different hash: ``changed``, with a diff.
   What is compared (and hashed, and diffed) is the comparison text (V3,
   ``services/comparison.py``). Texts are only compared if they were made
   with the same settings version, extractor version and comparison format.
4. Save (one short write transaction, all or nothing): the run's outcome, a
   new Observation for a baseline/change, a ChangeEvent for a change, and the
   monitor's status and next check time.

A failed fetch records a failed run and the error. It never creates,
replaces, or deletes an observation, so the last good text is kept. The same
holds when a CSS selector or XPath matches nothing (``no_matches``): a
redesigned page must not look like "everything was removed", and the monitor
never falls back to the whole page. Likewise if the ignore rules (V3) leave
nothing to compare (``all_content_ignored``). Expression modes are extracted in a
time-limited worker process (``extraction_runner.py``).

Overlap: a monitor can only have one check at a time. ``CheckRunner`` keeps
the IDs of monitors being checked in memory. That is enough because V1 runs a
single backend process; runs left ``running`` by a crash are marked failed at
startup (``recover_interrupted_runs``).

Edits during a check: if the URL or the comparison settings (what is watched,
the ignore rules) were changed
while the page was being fetched, the result belongs to the old settings and
is discarded (the run is recorded as failed with code ``url_changed``, a name
kept from V1). If the monitor was deleted,
nothing is saved. If it was paused, the result is saved but no next check is
scheduled.

Next check: ``last_attempt_at + interval`` (never in the past), for success
and permanent failures. This also coalesces missed schedules: after downtime
an overdue monitor gets one check, and the next one is a full interval after
it (no burst of catch-up checks).

Retries (V2, rules in ``retry_policy.py``): after a temporary failure (e.g.
timeout, HTTP 503) the next check is a retry a few minutes later instead, and
``Monitor.retry_attempt`` counts it; the run records ``retry_at``. Each
attempt is its own CheckRun (``attempt`` 1, 2, 3). The state is just
``next_check_at`` and the counter in the database, so it survives restarts,
and retries go through the scheduler like any check (same concurrency limit
and per-host pacing). Only a successful attempt can save an observation or a
change, so retries can never report a change twice.

Conditional requests (V2): after a successful check the monitor keeps the
response's ETag / Last-Modified and the URL that sent them. The next check
sends them only if the last saved text for the current settings was made by
today's extraction rules; a 304 "not modified" then counts as ``unchanged``
(``not_modified``), with no new observation. Any change of URL or settings
clears them (``services/monitors.py``). Comparison is still by content hash:
a new ETag with the same text is ``unchanged``.

Stopped checks: if a check is cancelled (e.g. at shutdown), its run is
recorded as failed with code ``interrupted`` and the monitor's schedule is not
moved, so it is retried as soon as checks run again.

Notifications: after a ``changed`` result is committed, an optional Telegram
message is sent in a background task. It never delays the check (a slow
Telegram can't hold up the scheduler) and its failure is only logged: the
saved result is never touched.
"""

import asyncio
import logging
import random
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.db.base import utcnow
from app.db.models import (
    ERROR_MESSAGE_MAX_LENGTH,
    ChangeEvent,
    CheckRun,
    CheckRunStatus,
    ComparisonConfig,
    DiffFormat,
    ExtractionMode,
    Monitor,
    MonitorStatus,
    Observation,
)
from app.db.session import begin_write
from app.services.comparison import (
    COMPARISON_FORMATS,
    NO_OPTIONS,
    ComparisonOptions,
    options_from_json,
)
from app.services.comparison_configs import current_config
from app.services.content import EXTRACTOR_VERSIONS, PageContent
from app.services.errors import NotFoundError, ServiceError
from app.services.extraction_config import ExtractionConfig, accepts, needs_expression
from app.services.extraction_errors import ALL_CONTENT_IGNORED, NO_MATCHES, ExtractionError
from app.services.extraction_runner import ExtractionRunner
from app.services.ignore_rules import Rules, rules_from_json
from app.services.json_diff import ChangeDiff, change_diff, json_diff_payload
from app.services.notifications import ChangeNotice, NotificationError, TelegramNotifier
from app.services.retry_policy import MAX_RETRIES, is_temporary, retry_delay_seconds
from app.services.safe_fetcher import FetchError, FetchResult, SafeFetcher, Validators

logger = logging.getLogger(__name__)

ERROR_URL_CHANGED = "url_changed"
ERROR_INTERRUPTED = "interrupted"
ERROR_INTERNAL = "internal_error"
ALL_IGNORED_MESSAGE = (
    "The ignore rules removed everything that is watched, so there is nothing to compare. "
    "The last saved text is kept; check the rules."
)
# Messages waiting to be sent (Telegram slow or down). Beyond this, new ones are
# skipped: a long queue would only deliver stale news, late.
MAX_PENDING_NOTIFICATIONS = 20


class CheckInProgressError(ServiceError):
    status_code = 409
    code = "check_in_progress"

    def __init__(self) -> None:
        super().__init__("A check of this monitor is already running")


class MonitorPausedError(ServiceError):
    status_code = 409
    code = "monitor_paused"

    def __init__(self) -> None:
        super().__init__("The monitor is paused; resume it to run checks")


@dataclass(frozen=True)
class _Started:
    run_id: int
    monitor_id: int
    url: str
    url_revision: int
    config: ExtractionConfig
    config_id: int  # the settings version (comparison_configs row) in use
    started_at: datetime
    attempt: int
    validators: Validators | None
    rules: Rules = ()  # the settings version's ignore rules
    options: ComparisonOptions = NO_OPTIONS  # and its comparison options


@dataclass(frozen=True)
class _Failure:
    code: str
    message: str
    http_status: int | None = None
    retry_after_seconds: int | None = None


@dataclass(frozen=True)
class _Previous:
    id: int
    content_hash: str
    compared_text: str
    extractor_version: str | None
    config: ExtractionConfig
    config_id: int
    comparison_format: str

    @classmethod
    def of(cls, obs: Observation) -> _Previous:
        return cls(
            obs.id,
            obs.content_hash,
            obs.compared_text,
            obs.extractor_version,
            ExtractionConfig(obs.extraction_mode, obs.extraction_expression),
            obs.config_id,
            obs.comparison_format,
        )


class CheckRunner:
    """Runs checks; guarantees at most one check per monitor at a time."""

    def __init__(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        fetcher: SafeFetcher,
        settings: Settings,
        *,
        clock: Callable[[], datetime] = utcnow,
        notifier: TelegramNotifier | None = None,
        extraction: ExtractionRunner | None = None,
        jitter: Callable[[], float] = lambda: random.uniform(-1.0, 1.0),  # noqa: S311
    ) -> None:
        self._sessionmaker = sessionmaker
        self._fetcher = fetcher
        self._settings = settings
        self._extraction = extraction or ExtractionRunner.from_settings(settings)
        self._clock = clock
        self._jitter = jitter  # spreads retries (not security-relevant randomness)
        self._notifier = notifier
        self._running: set[int] = set()
        self._notifications: set[asyncio.Task[None]] = set()

    def is_running(self, monitor_id: int) -> bool:
        return monitor_id in self._running

    @property
    def running_count(self) -> int:
        return len(self._running)

    async def run_check(self, monitor_id: int) -> CheckRun:
        """Check one monitor now and return the finished CheckRun.

        Raises NotFoundError, MonitorPausedError, or CheckInProgressError.
        Problems with the website itself are not exceptions: they are
        recorded as a failed run and returned.
        """
        # Check-and-add with no ``await`` in between: atomic in asyncio.
        if monitor_id in self._running:
            raise CheckInProgressError()
        self._running.add(monitor_id)
        try:
            run = await self._run(monitor_id)
        finally:
            self._running.discard(monitor_id)
        # The result is committed at this point; notifying can't affect it.
        if run.status == CheckRunStatus.CHANGED and self._notifier is not None:
            self._schedule_notification(self._notifier, run)
        return run

    def _schedule_notification(self, notifier: TelegramNotifier, run: CheckRun) -> None:
        if len(self._notifications) >= MAX_PENDING_NOTIFICATIONS:
            logger.warning(
                "Telegram notification for check %s skipped: too many messages waiting", run.id
            )
            return
        task = asyncio.create_task(self._notify_change(notifier, run))
        self._notifications.add(task)
        task.add_done_callback(self._notifications.discard)

    async def _notify_change(self, notifier: TelegramNotifier, run: CheckRun) -> None:
        try:
            async with self._sessionmaker() as session:
                row = (
                    await session.execute(
                        select(ChangeEvent, Monitor.name, Observation.requested_url)
                        .join(Monitor, Monitor.id == ChangeEvent.monitor_id)
                        .join(Observation, Observation.id == ChangeEvent.current_observation_id)
                        .where(ChangeEvent.current_observation_id == run.observation_id)
                    )
                ).first()
            if row is None:
                return  # deleted in the meantime: nothing to tell
            change, monitor_name, checked_url = row
            await notifier.send_change(
                ChangeNotice(
                    change_id=change.id,
                    monitor_name=monitor_name,
                    # The URL that was checked (the monitor's may have been edited since).
                    monitor_url=checked_url,
                    detected_at=change.created_at,
                    added_lines=change.added_lines,
                    removed_lines=change.removed_lines,
                    json_paths=_json_paths(change),
                )
            )
        except NotificationError as exc:
            logger.warning("Telegram notification for check %s failed: %s", run.id, exc.message)
        except Exception as exc:
            # No traceback: it could carry the Telegram address, which holds the token.
            logger.warning(
                "Telegram notification for check %s failed (%s)", run.id, type(exc).__name__
            )

    async def close(self, grace_seconds: float) -> None:
        """Give pending notifications a moment to finish, then cancel them."""
        pending = set(self._notifications)
        if not pending:
            return
        _, still_running = await asyncio.wait(pending, timeout=grace_seconds)
        for task in still_running:
            task.cancel()
        await asyncio.gather(*still_running, return_exceptions=True)

    async def _run(self, monitor_id: int) -> CheckRun:
        started = await self._start(monitor_id)
        try:
            return await self._process(started)
        except asyncio.CancelledError:
            # Stopped from outside (e.g. shutdown). Record that, then let the
            # cancellation continue. The monitor stays due and is retried.
            await self._record_interrupted(started)
            raise

    async def _record_interrupted(self, started: _Started) -> None:
        # Shielded so the short save completes even if cancelled again.
        try:
            await asyncio.shield(self._finish(started, interrupted=True))
        except asyncio.CancelledError:
            raise
        except Exception:
            # Not fatal: startup recovery marks leftover "running" runs.
            logger.warning("Could not record interrupted check %s", started.run_id)

    async def _process(self, started: _Started) -> CheckRun:
        monitor_id = started.monitor_id
        try:
            fetched = await self._fetcher.fetch(
                started.url, accept=accepts(started.config.mode), validators=started.validators
            )
            if fetched.not_modified:
                return await self._finish_not_modified(started, fetched)
            content = await self._extraction.run(
                fetched.body, fetched.charset, started.config, started.rules, started.options
            )
            if needs_expression(started.config.mode) and content.match_count == 0:
                raise ExtractionError(NO_MATCHES, _no_matches_message(started.config))
            if started.rules and content.text and not content.comparison_text:
                raise ExtractionError(ALL_CONTENT_IGNORED, ALL_IGNORED_MESSAGE)
            previous = await self._latest_observation(started)
            diff = None
            if (
                previous is not None
                and _comparable(previous, content, started)
                and previous.content_hash != content.content_hash
            ):
                # Diffing is CPU work on up to two large texts: off the event loop.
                diff = await asyncio.to_thread(
                    change_diff,
                    previous.compared_text,
                    content.comparison_text,
                    comparison_format=content.comparison_format,
                    as_list=started.config.mode == ExtractionMode.JSON_PATH,
                )
        except FetchError as exc:
            return await self._finish(
                started,
                error=_Failure(exc.code, exc.message, exc.http_status, exc.retry_after_seconds),
            )
        except ExtractionError as exc:
            return await self._finish(
                started, error=_Failure(exc.code, exc.message, fetched.status_code)
            )
        except Exception:
            # Never leave a run stuck in "running" because of a bug; the
            # details go to the log, not to the API.
            logger.exception("Unexpected error while checking monitor %s", monitor_id)
            return await self._finish(
                started,
                error=_Failure(ERROR_INTERNAL, "Unexpected error while processing the page"),
            )
        try:
            return await self._finish(
                started, fetched=fetched, content=content, previous=previous, diff=diff
            )
        except ServiceError:
            raise
        except Exception:
            # Saving failed and was rolled back as a whole (no half-saved
            # observation/change). Record the attempt as failed instead.
            logger.exception("Could not save the result of checking monitor %s", monitor_id)
            return await self._finish(
                started, error=_Failure(ERROR_INTERNAL, "Unexpected error while saving the result")
            )

    async def _finish_not_modified(self, started: _Started, fetched: FetchResult) -> CheckRun:
        """304: the website confirms the last saved text is still current."""
        previous = await self._latest_observation(started)
        if previous is None or not _validators_apply(previous, started.config, started.config_id):
            # Validators are only sent when they apply (see _start), so only an
            # edit racing this check gets here. Its new settings need a full fetch.
            return await self._finish(
                started,
                error=_Failure(
                    "bad_response",
                    "The website answered “not modified”, but there is no saved text "
                    "to keep; the next check fetches the page in full",
                    fetched.status_code,
                ),
                clear_validators=True,
            )
        return await self._finish(started, fetched=fetched, previous=previous)

    async def _start(self, monitor_id: int) -> _Started:
        async with self._sessionmaker() as session:
            await begin_write(session)
            monitor = await session.get(Monitor, monitor_id)
            if monitor is None:
                raise NotFoundError("Monitor not found")
            if not monitor.is_active:
                raise MonitorPausedError()
            now = self._clock()
            attempt = monitor.retry_attempt + 1
            run = CheckRun(
                monitor_id=monitor_id,
                started_at=now,
                status=CheckRunStatus.RUNNING,
                attempt=attempt,
            )
            session.add(run)
            monitor.last_attempt_at = now
            version = await current_config(session, monitor, now)
            config = ExtractionConfig(version.extraction_mode, version.extraction_expression)
            validators = await _usable_validators(session, monitor, config, version)
            await session.commit()
            return _Started(
                run.id,
                monitor_id,
                monitor.url,
                monitor.url_revision,
                config,
                version.id,
                now,
                attempt,
                validators,
                rules_from_json(version.ignore_rules),
                options_from_json(version.normalization),
            )

    async def _latest_observation(self, started: _Started) -> _Previous | None:
        async with self._sessionmaker() as session:
            obs = await session.scalar(
                select(Observation)
                .where(
                    Observation.monitor_id == started.monitor_id,
                    Observation.url_revision == started.url_revision,
                )
                .order_by(Observation.fetched_at.desc(), Observation.id.desc())
                .limit(1)
            )
            return None if obs is None else _Previous.of(obs)

    async def _finish(
        self,
        started: _Started,
        *,
        fetched: FetchResult | None = None,
        content: PageContent | None = None,
        previous: _Previous | None = None,
        diff: ChangeDiff | None = None,
        error: _Failure | None = None,
        interrupted: bool = False,
        clear_validators: bool = False,
    ) -> CheckRun:
        async with self._sessionmaker() as session:
            await begin_write(session)
            run = await session.get(CheckRun, started.run_id)
            monitor = await session.get(Monitor, started.monitor_id)
            if run is None or monitor is None:
                # Deleted while the page was being fetched; history went with it.
                raise NotFoundError("The monitor was deleted while it was being checked")
            if run.status != CheckRunStatus.RUNNING:
                # Already finished (a late "interrupted" after the result was
                # saved): a run's outcome is recorded exactly once.
                return run

            now = self._clock()
            run.finished_at = now
            run.duration_ms = max(0, int((now - started.started_at).total_seconds() * 1000))

            # In these two cases only the run is recorded: the monitor's status
            # and schedule are left alone (they don't describe the website).
            if monitor.url_revision != started.url_revision:
                # The result is for the old URL or settings; the new ones keep
                # their own state.
                run.status = CheckRunStatus.FAILED
                run.error_code = ERROR_URL_CHANGED
                run.error_message = (
                    "The monitor's URL or comparison settings were changed during this "
                    "check; the result was discarded"
                )
                await session.commit()
                return run
            if interrupted:
                # next_check_at is unchanged, so the monitor is still due.
                run.status = CheckRunStatus.FAILED
                run.error_code = ERROR_INTERRUPTED
                run.error_message = "The check was stopped before it finished"
                await session.commit()
                return run

            if clear_validators:
                _set_validators(monitor, None)
            regular = max(
                now, started.started_at + timedelta(seconds=monitor.check_interval_seconds)
            )
            retry_at = None
            if fetched is not None and fetched.not_modified and previous is not None:
                _save_not_modified(monitor, run, fetched, previous, now)
            elif error is not None or fetched is None or content is None:
                failure = error or _Failure(ERROR_INTERNAL, "Unexpected error")
                run.status = CheckRunStatus.FAILED
                run.error_code = failure.code
                run.error_message = _bounded(failure.message)
                run.http_status_code = failure.http_status
                run.retry_after_seconds = failure.retry_after_seconds
                monitor.last_status = MonitorStatus.FAILED
                monitor.last_error = run.error_message
                retry_at = self._retry_time(started, failure, now, regular)
            else:
                await _save_success(
                    session, started, monitor, run, fetched, content, previous, diff, now
                )

            if monitor.is_active and retry_at is not None:
                run.retry_at = retry_at
                monitor.retry_attempt = started.attempt  # retries done so far
                monitor.next_check_at = retry_at
            else:
                # Success, a permanent failure, retries used up, or paused: the
                # current scheduled check is over.
                monitor.retry_attempt = 0
                if monitor.is_active:
                    monitor.next_check_at = regular
            await session.commit()
            return run

    def _retry_time(
        self, started: _Started, failure: _Failure, now: datetime, regular: datetime
    ) -> datetime | None:
        """When to retry this failed attempt, or None (see retry_policy.py)."""
        retry = started.attempt  # attempt 1 failed -> retry 1
        if retry > MAX_RETRIES or not is_temporary(failure.code, failure.http_status):
            return None
        delay = retry_delay_seconds(
            retry, retry_after_seconds=failure.retry_after_seconds, jitter=self._jitter()
        )
        retry_at = now + timedelta(seconds=delay)
        # Never later than the regular check would have been: then it is that check.
        return retry_at if retry_at < regular else None


async def _save_success(
    session: AsyncSession,
    started: _Started,
    monitor: Monitor,
    run: CheckRun,
    fetched: FetchResult,
    content: PageContent,
    previous: _Previous | None,
    diff: ChangeDiff | None,
    now: datetime,
) -> None:
    run.http_status_code = fetched.status_code
    monitor.last_success_at = now
    monitor.last_error = None
    _set_validators(monitor, fetched)

    comparable = previous is not None and _comparable(previous, content, started)
    if previous is not None and comparable and previous.content_hash == content.content_hash:
        run.status = CheckRunStatus.UNCHANGED
        run.observation_id = previous.id
        monitor.last_status = MonitorStatus.UNCHANGED
        return

    observation = Observation(
        monitor_id=started.monitor_id,
        url_revision=started.url_revision,
        fetched_at=now,
        requested_url=started.url,
        final_url=fetched.final_url,
        http_status_code=fetched.status_code,
        content_type=fetched.content_type,
        extracted_text=content.text,
        # Stored only when it differs (NULL: the extracted text was compared).
        comparison_text=(
            None if content.comparison_text == content.text else content.comparison_text
        ),
        comparison_format=content.comparison_format,
        text_truncated=content.truncated,
        content_hash=content.content_hash,
        response_bytes=fetched.response_bytes,
        extractor_version=content.extractor_version,
        extraction_mode=started.config.mode,
        extraction_expression=started.config.expression,
        match_count=content.match_count,
        config_id=started.config_id,
        ignored_counts=list(content.ignore_counts) if started.rules else None,
    )
    session.add(observation)
    await session.flush()  # assigns observation.id
    run.observation_id = observation.id

    if previous is not None and comparable and diff is not None:
        run.status = CheckRunStatus.CHANGED
        monitor.last_status = MonitorStatus.CHANGED
        session.add(
            ChangeEvent(
                monitor_id=started.monitor_id,
                previous_observation_id=previous.id,
                current_observation_id=observation.id,
                created_at=now,
                diff_text=diff.text.text,
                diff_truncated=diff.text.truncated,
                diff_approximate=diff.text.approximate,
                added_lines=diff.text.added_lines,
                removed_lines=diff.text.removed_lines,
                **_structural(diff),
            )
        )
    else:
        # First success for this URL and settings, or the extraction rules or
        # settings differ from the last observation's (text made differently
        # would differ even though the page did not): this is the new baseline.
        run.status = CheckRunStatus.BASELINE
        monitor.last_status = MonitorStatus.UNCHANGED


def _json_paths(change: ChangeEvent) -> tuple[int, int, int] | None:
    if change.paths_changed is None or change.paths_added is None or change.paths_removed is None:
        return None
    return change.paths_changed, change.paths_added, change.paths_removed


def _structural(diff: ChangeDiff) -> dict[str, Any]:
    """The change event's structural diff columns (V3; JSON monitors)."""
    if diff.json is None:
        return {"diff_format": DiffFormat.UNIFIED_1}
    return {
        "diff_format": DiffFormat.JSON_1,
        "json_diff": json_diff_payload(diff.json),
        "paths_added": diff.json.added,
        "paths_removed": diff.json.removed,
        "paths_changed": diff.json.changed,
    }


def _save_not_modified(
    monitor: Monitor, run: CheckRun, fetched: FetchResult, previous: _Previous, now: datetime
) -> None:
    run.status = CheckRunStatus.UNCHANGED
    run.not_modified = True
    run.http_status_code = fetched.status_code
    run.observation_id = previous.id
    monitor.last_status = MonitorStatus.UNCHANGED
    monitor.last_success_at = now
    monitor.last_error = None
    # A 304 may carry updated validators for the same version; keep the rest.
    if fetched.etag is not None:
        monitor.http_etag = fetched.etag
    if fetched.last_modified is not None:
        monitor.http_last_modified = fetched.last_modified


def _set_validators(monitor: Monitor, fetched: FetchResult | None) -> None:
    """Keep the validators of a successful full response (or clear them)."""
    if fetched is None or (fetched.etag is None and fetched.last_modified is None):
        monitor.http_etag = monitor.http_last_modified = monitor.http_validators_url = None
        return
    monitor.http_etag = fetched.etag
    monitor.http_last_modified = fetched.last_modified
    monitor.http_validators_url = fetched.final_url


async def _usable_validators(
    session: AsyncSession, monitor: Monitor, config: ExtractionConfig, version: ComparisonConfig
) -> Validators | None:
    """The stored validators, if a 304 may stand for the last saved text."""
    if monitor.http_validators_url is None or (
        monitor.http_etag is None and monitor.http_last_modified is None
    ):
        return None
    latest = await session.scalar(
        select(Observation)
        .where(
            Observation.monitor_id == monitor.id,
            Observation.url_revision == monitor.url_revision,
        )
        .order_by(Observation.fetched_at.desc(), Observation.id.desc())
        .limit(1)
    )
    if latest is None or not _validators_apply(_Previous.of(latest), config, version.id):
        return None
    return Validators(monitor.http_validators_url, monitor.http_etag, monitor.http_last_modified)


def _validators_apply(previous: _Previous, config: ExtractionConfig, config_id: int) -> bool:
    """A 304 means "same response as before": that stands for the last saved
    text only if the text was made by today's rules from the same settings."""
    return (
        previous.config_id == config_id
        and previous.config == config
        and previous.extractor_version == EXTRACTOR_VERSIONS.get(config.mode)
        and previous.comparison_format == COMPARISON_FORMATS.get(config.mode)
    )


def _no_matches_message(config: ExtractionConfig) -> str:
    if config.mode == ExtractionMode.JSON_PATH:
        return (
            "Nothing in the JSON matches the JSONPath. The response may have changed its "
            "structure; the last saved text is kept."
        )
    what = "CSS selector" if config.mode == ExtractionMode.HTML_CSS_SELECTOR else "XPath"
    return (
        f"Nothing on the page matches the {what}. The page may have changed its layout; "
        "the last saved text is kept."
    )


def _comparable(previous: _Previous, content: PageContent, started: _Started) -> bool:
    """Only text made by the same rules from the same part of the response,
    with the same settings version, is compared. (A settings edit also
    increments ``url_revision``; this check is a second line of defence.)"""
    return (
        previous.config_id == started.config_id
        and previous.config == started.config
        and previous.extractor_version == content.extractor_version
        and previous.comparison_format == content.comparison_format
    )


def _bounded(message: str) -> str:
    if len(message) <= ERROR_MESSAGE_MAX_LENGTH:
        return message
    return message[: ERROR_MESSAGE_MAX_LENGTH - 1] + "…"


async def recover_interrupted_runs(
    sessionmaker: async_sessionmaker[AsyncSession], *, now: datetime | None = None
) -> int:
    """Mark runs left ``running`` by a crash or forced stop as failed.

    Called at startup, before any check can start, so every ``running`` row
    is necessarily stale. Their monitors keep their schedule and are checked
    again when due.
    """
    async with sessionmaker() as session:
        await begin_write(session)
        result = await session.execute(
            update(CheckRun)
            .where(CheckRun.status == CheckRunStatus.RUNNING)
            .values(
                status=CheckRunStatus.FAILED,
                finished_at=now or utcnow(),
                error_code=ERROR_INTERRUPTED,
                error_message="The backend stopped before this check finished",
            )
        )
        await session.commit()
    count: int = getattr(result, "rowcount", 0) or 0
    if count:
        logger.warning("Marked %d interrupted check run(s) as failed", count)
    return count
