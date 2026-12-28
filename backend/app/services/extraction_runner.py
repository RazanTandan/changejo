"""Run content extraction off the event loop, with a hard time limit where needed.

Whole page (V1) or whole JSON, without ignore rules: linear-time code in a
thread, as before.

CSS selector / XPath / JSONPath, and any mode with ignore rules (V3, they are
expressions too): a fresh worker process per extraction. Some expressions
take a very long time on large pages (``//p[count(preceding::p) < 3]`` took
10 s on a 0.8 MB page), and lxml's C code cannot be interrupted from inside
the process. A separate process can be stopped: after
``APP_EXTRACTION_TIMEOUT_SECONDS`` it is killed and the extraction fails with
``extraction_timeout``. A crash in the worker cannot take the backend down
either. The time limit starts once the worker is ready, so a slow process
start does not count against the expression.

The worker limits time and contains crashes; it is not a security boundary
(results come back pickled, and the worker runs our own code with the same
rights as the backend). Page content only ever reaches it as data.

At most ``APP_MAX_CONCURRENT_CHECKS`` workers run at once (checks and
previews together). Workers use the "spawn" start method on every platform:
a forked copy of a running asyncio server is not safe.
"""

import asyncio
import logging
import multiprocessing
from collections.abc import Callable
from multiprocessing.connection import Connection
from typing import Any, Protocol

from app.core.config import Settings
from app.services.comparison import NO_OPTIONS, ComparisonOptions
from app.services.content import PageContent, process_content
from app.services.extraction_config import ExtractionConfig, needs_expression
from app.services.extraction_errors import (
    EXTRACTION_FAILED,
    EXTRACTION_TIMEOUT,
    ExtractionError,
)
from app.services.ignore_rules import Rules

logger = logging.getLogger(__name__)

_CONTEXT = multiprocessing.get_context("spawn")
_READY = "ready"
# Generous: starting Python and importing the parsers can be slow on a busy machine.
_STARTUP_TIMEOUT_SECONDS = 60.0

Target = Callable[..., None]


class _Receiver(Protocol):
    """The receiving end of a pipe (``Connection``; ``PipeConnection`` on Windows)."""

    def poll(self, timeout: float | None = ...) -> bool: ...
    def recv(self) -> Any: ...


def extract_in_worker(
    conn: Connection,
    body: bytes,
    charset: str | None,
    config: ExtractionConfig,
    max_chars: int,
    max_matches: int,
    rules: Rules = (),
    options: ComparisonOptions = NO_OPTIONS,
    keep_raw: bool = False,
) -> None:
    """Runs in the worker process. Sends ``_READY``, then exactly one outcome."""
    try:
        conn.send(_READY)
        try:
            content = process_content(
                body,
                charset,
                config,
                max_chars=max_chars,
                max_matches=max_matches,
                rules=rules,
                options=options,
                keep_raw=keep_raw,
            )
        except ExtractionError as exc:
            conn.send(("error", exc.code, exc.message))
        except Exception as exc:  # a bug or a parser failure; details stay here
            conn.send(("crash", type(exc).__name__))
        else:
            conn.send(("ok", content))
    finally:
        conn.close()


class ExtractionRunner:
    def __init__(
        self,
        *,
        max_chars: int,
        max_matches: int,
        timeout_seconds: float,
        max_workers: int,
        target: Target = extract_in_worker,  # replaceable in tests
    ) -> None:
        self._max_chars = max_chars
        self._max_matches = max_matches
        self._timeout = timeout_seconds
        self._workers = asyncio.Semaphore(max_workers)
        self._target = target

    @classmethod
    def from_settings(cls, settings: Settings) -> ExtractionRunner:
        return cls(
            max_chars=settings.max_extracted_text_chars,
            max_matches=settings.extraction_max_matches,
            timeout_seconds=settings.extraction_timeout_seconds,
            max_workers=settings.max_concurrent_checks,
        )

    async def run(
        self,
        body: bytes,
        charset: str | None,
        config: ExtractionConfig,
        rules: Rules = (),
        options: ComparisonOptions = NO_OPTIONS,
        *,
        keep_raw: bool = False,
    ) -> PageContent:
        """Extract with ``config``, ``rules`` and ``options``. Raises
        ``ExtractionError`` (see extraction_errors.py). ``keep_raw``: also the
        text before normalization (the preview)."""
        if not needs_expression(config.mode) and not rules:
            # Linear-time code (the options too): no worker needed.
            return await asyncio.to_thread(
                process_content,
                body,
                charset,
                config,
                max_chars=self._max_chars,
                options=options,
                keep_raw=keep_raw,
            )
        async with self._workers:
            return await self._in_worker(body, charset, config, rules, options, keep_raw)

    async def _in_worker(
        self,
        body: bytes,
        charset: str | None,
        config: ExtractionConfig,
        rules: Rules,
        options: ComparisonOptions,
        keep_raw: bool,
    ) -> PageContent:
        receiver, sender = _CONTEXT.Pipe(duplex=False)
        args = (sender, body, charset, config, self._max_chars, self._max_matches, rules)
        process = _CONTEXT.Process(
            target=self._target,
            args=(*args, options, keep_raw),
            daemon=True,  # never outlives the backend
        )
        try:
            # start() hands the job to the new process; it can block briefly.
            await asyncio.to_thread(process.start)
            sender.close()  # the worker holds its own copy; EOF if it dies
            if await self._receive(receiver, wait_seconds=_STARTUP_TIMEOUT_SECONDS) != _READY:
                raise _failed()
            if not await asyncio.to_thread(receiver.poll, self._timeout):
                raise ExtractionError(
                    EXTRACTION_TIMEOUT,
                    f"Reading the selected part took longer than {_seconds(self._timeout)} "
                    "and was stopped. Try a simpler expression.",
                )
            outcome = await self._receive(receiver)  # poll() said it is there
        finally:
            # Also runs on cancellation (shutdown): the worker never keeps running.
            _stop(process)
            receiver.close()
            sender.close()
        return _result(outcome)

    @staticmethod
    async def _receive(receiver: _Receiver, *, wait_seconds: float | None = None) -> Any:
        if wait_seconds is not None and not await asyncio.to_thread(receiver.poll, wait_seconds):
            raise _failed()
        try:
            return receiver.recv()
        except EOFError, OSError:
            raise _failed() from None  # the worker died without answering


def _result(outcome: Any) -> PageContent:
    match outcome:
        case ("ok", PageContent() as content):
            return content
        case ("error", str(code), str(message)):
            raise ExtractionError(code, message)
        case ("crash", str(kind)):
            logger.warning("Extraction worker failed with %s", kind)
    raise _failed()


def _seconds(value: float) -> str:
    return f"{value:g} second{'' if value == 1 else 's'}"


def _failed() -> ExtractionError:
    return ExtractionError(
        EXTRACTION_FAILED, "The page could not be processed with this expression."
    )


def _stop(process: multiprocessing.process.BaseProcess) -> None:
    if process.pid is None:  # never started
        return
    if process.is_alive():
        process.kill()
    process.join(timeout=5)  # a killed process exits at once; this only reaps it
    if not process.is_alive():
        process.close()  # release its handles now rather than at garbage collection
