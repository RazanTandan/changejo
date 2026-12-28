"""Worker processes for CSS/XPath extraction (services/extraction_runner.py).

The replacement targets below run in real worker processes, so they must be
module-level functions (the worker imports this module to find them).
"""

import asyncio
import logging
import multiprocessing
import os
import time
from multiprocessing.connection import Connection
from pathlib import Path

import pytest

from app.db.models import ExtractionMode
from app.services import extraction_runner
from app.services.content import process_content
from app.services.extraction_config import FULL_PAGE, ExtractionConfig
from app.services.extraction_errors import (
    EXTRACTION_FAILED,
    EXTRACTION_TIMEOUT,
    TOO_MANY_MATCHES,
    ExtractionError,
)
from app.services.extraction_runner import ExtractionRunner, Target, extract_in_worker

CSS = ExtractionConfig(ExtractionMode.HTML_CSS_SELECTOR, "p")
XPATH = ExtractionConfig(ExtractionMode.HTML_XPATH, "//p")
PAGE = b"<html><head><title>T</title></head><body><p>One</p><p>Two</p></body></html>"


def runner(
    *, timeout: float = 10.0, workers: int = 4, target: Target = extract_in_worker
) -> ExtractionRunner:
    return ExtractionRunner(
        max_chars=10_000,
        max_matches=100,
        timeout_seconds=timeout,
        max_workers=workers,
        target=target,
    )


# --- replacement workers ---------------------------------------------------------------


def sleep_forever(conn: Connection, *args: object) -> None:
    conn.send("ready")
    time.sleep(600)


def exit_after_ready(conn: Connection, *args: object) -> None:
    conn.send("ready")
    os._exit(3)  # like a crash in C code: no answer, no cleanup


def exit_at_once(conn: Connection, *args: object) -> None:
    os._exit(3)


def answer_nonsense(conn: Connection, *args: object) -> None:
    conn.send("ready")
    conn.send(("ok", "not page content"))


def fail_unexpectedly(conn: Connection, *args: object) -> None:
    """The real worker, with extraction raising an unexpected error (like a bug would)."""

    def broken(*_args: object, **_kwargs: object) -> None:
        raise ValueError("secret detail from inside the parser")

    extraction_runner.process_content = broken  # type: ignore[attr-defined,assignment]
    extract_in_worker(conn, *args)  # type: ignore[arg-type]


def start_slowly(conn: Connection, *args: object) -> None:
    time.sleep(1.5)  # a slow process start, before the worker is ready
    extract_in_worker(conn, *args)  # type: ignore[arg-type]


def record_and_extract(
    conn: Connection,
    body: bytes,
    charset: str | None,
    config: ExtractionConfig,
    max_chars: int,
    max_matches: int,
    rules: object = (),
) -> None:
    # ``body`` carries a file name; the job writes when it ran.
    started = time.monotonic()
    time.sleep(0.4)
    Path(body.decode()).write_text(f"{started} {time.monotonic()}", encoding="utf-8")
    extract_in_worker(conn, PAGE, charset, config, max_chars, max_matches)


def no_workers_left() -> bool:
    return not multiprocessing.active_children()


# --- results ---------------------------------------------------------------------------


@pytest.mark.parametrize("config", [CSS, XPATH])
async def test_worker_result_equals_direct_extraction(config: ExtractionConfig) -> None:
    content = await runner().run(PAGE, "utf-8", config)
    assert content == process_content(PAGE, "utf-8", config, max_chars=10_000, max_matches=100)
    assert content.text == "One\n\nTwo" and content.match_count == 2
    assert no_workers_left()


async def test_extraction_errors_come_back_from_the_worker() -> None:
    with pytest.raises(ExtractionError) as info:
        await runner().run(b"<p>x</p>" * 101, "utf-8", CSS)
    assert info.value.code == TOO_MANY_MATCHES


async def test_whole_page_does_not_use_a_worker() -> None:
    content = await runner(target=exit_at_once).run(PAGE, "utf-8", FULL_PAGE)
    assert content.text == "One\n\nTwo" and content.match_count is None


# --- time limit ------------------------------------------------------------------------


async def test_a_worker_that_takes_too_long_is_stopped() -> None:
    started = time.monotonic()
    with pytest.raises(ExtractionError) as info:
        await runner(timeout=0.5, target=sleep_forever).run(PAGE, "utf-8", CSS)
    assert info.value.code == EXTRACTION_TIMEOUT
    assert info.value.message == (
        "Reading the selected part took longer than 0.5 seconds and was stopped. "
        "Try a simpler expression."
    )
    # Process start (well under a second here) + the 0.5 s limit; never the 600 s sleep.
    assert time.monotonic() - started < 8
    assert no_workers_left()


async def test_a_really_slow_xpath_is_stopped() -> None:
    # Quadratic: each <p> counts all <p> before it (several seconds here).
    page = b"<html><body>" + b"<p>x</p>" * 20_000 + b"</body></html>"
    slow = ExtractionConfig(ExtractionMode.HTML_XPATH, "//p[count(preceding::p) < 3]")
    with pytest.raises(ExtractionError) as info:
        await runner(timeout=0.5).run(page, "utf-8", slow)
    assert info.value.code == EXTRACTION_TIMEOUT
    assert no_workers_left()


async def test_process_start_does_not_count_against_the_limit() -> None:
    content = await runner(timeout=0.8, target=start_slowly).run(PAGE, "utf-8", CSS)
    assert content.match_count == 2


# --- failures --------------------------------------------------------------------------


@pytest.mark.parametrize("target", [exit_after_ready, exit_at_once, answer_nonsense])
async def test_a_failing_worker_is_an_extraction_failure(target: Target) -> None:
    with pytest.raises(ExtractionError) as info:
        await runner(target=target).run(PAGE, "utf-8", CSS)
    assert info.value.code == EXTRACTION_FAILED
    assert info.value.message == "The page could not be processed with this expression."
    assert no_workers_left()


async def test_unexpected_errors_in_the_worker_are_logged_without_details(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING), pytest.raises(ExtractionError) as info:
        await runner(target=fail_unexpectedly).run(PAGE, "utf-8", CSS)
    assert info.value.code == EXTRACTION_FAILED
    assert "ValueError" in caplog.text
    assert "secret detail" not in caplog.text and "secret detail" not in info.value.message


# --- cancellation and concurrency ------------------------------------------------------


async def test_cancelling_stops_the_worker() -> None:
    task = asyncio.create_task(runner(target=sleep_forever).run(PAGE, "utf-8", CSS))
    for _ in range(200):
        await asyncio.sleep(0.05)
        if multiprocessing.active_children():
            break
    assert multiprocessing.active_children(), "the worker never started"
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert no_workers_left()


async def test_worker_limit_is_respected(tmp_path: Path) -> None:
    shared = runner(workers=1, target=record_and_extract)
    files = [tmp_path / f"job{i}.txt" for i in range(3)]
    results = await asyncio.gather(
        *(shared.run(str(path).encode(), "utf-8", CSS) for path in files)
    )
    assert [r.match_count for r in results] == [2, 2, 2]
    spans = sorted(tuple(map(float, f.read_text().split())) for f in files)
    for (_, end), (start, _) in zip(spans, spans[1:], strict=False):
        assert start >= end, "two workers ran at the same time"
