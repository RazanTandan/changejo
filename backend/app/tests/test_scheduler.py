"""Scheduler: due-monitor selection, concurrency, overlap, pause, missed-schedule
coalescing, restart recovery, wake-up, and graceful shutdown.

Most tests call ``tick()`` directly (deterministic). The end-to-end tests run
the real APScheduler loop with the app's startup/shutdown.
"""

import asyncio
import itertools
import logging
import random
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.base import utcnow
from app.db.models import ChangeEvent, CheckRun, Monitor, Observation
from app.main import create_app
from app.services.safe_fetcher import Accept, FetchError, FetchResult, Validators
from app.services.scheduler import Scheduler, due_monitor_ids
from app.tests.conftest import make_settings
from app.tests.test_checks import StubWebsite, create, get_json, page


@asynccontextmanager
async def running_app(
    tmp_path: Path, site: StubWebsite, **overrides: Any
) -> AsyncIterator[tuple[FastAPI, AsyncClient]]:
    application = create_app(make_settings(tmp_path, **overrides), fetcher=site)
    async with application.router.lifespan_context(application):
        transport = ASGITransport(app=application, raise_app_exceptions=False)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            yield application, client


@pytest.fixture
def site() -> StubWebsite:
    return StubWebsite()


@pytest.fixture
async def app_client(
    tmp_path: Path, site: StubWebsite
) -> AsyncIterator[tuple[FastAPI, AsyncClient]]:
    # Scheduler loop off: tests drive ``tick()`` themselves.
    async with running_app(tmp_path, site, max_concurrent_checks=2) as pair:
        yield pair


def sessionmaker_of(app: FastAPI) -> async_sessionmaker[AsyncSession]:
    sessionmaker: async_sessionmaker[AsyncSession] = app.state.sessionmaker
    return sessionmaker


async def wait_until(condition: Callable[[], Awaitable[bool]], seconds: float = 5) -> None:
    """Poll until ``condition()`` is true (fails after ``seconds``). Polling is
    the right tool here: the state lives in the database, which sends no events."""
    async with asyncio.timeout(seconds):
        while not await condition():  # noqa: ASYNC110
            await asyncio.sleep(0.02)


def fetches(site: StubWebsite, n: int) -> Callable[[], Awaitable[bool]]:
    async def reached() -> bool:
        return len(site.calls) >= n

    return reached


async def idle(scheduler: Scheduler) -> None:
    async def no_checks() -> bool:
        return scheduler.running_checks == 0

    await wait_until(no_checks)


async def runs_for(app: FastAPI, monitor_id: int) -> list[CheckRun]:
    async with sessionmaker_of(app)() as session:
        result = await session.scalars(
            select(CheckRun).where(CheckRun.monitor_id == monitor_id).order_by(CheckRun.id)
        )
        return list(result)


async def set_next_check(app: FastAPI, monitor_id: int, when: datetime | None) -> None:
    async with sessionmaker_of(app)() as session:
        await session.execute(
            update(Monitor).where(Monitor.id == monitor_id).values(next_check_at=when)
        )
        await session.commit()


# --- which monitors are due ----------------------------------------------------------


async def test_due_query_selects_active_overdue_monitors_most_overdue_first(
    app_client: tuple[FastAPI, AsyncClient],
) -> None:
    app, client = app_client
    now = utcnow()
    ids = [(await create(client, f"https://example.com/{i}"))["id"] for i in range(5)]
    await set_next_check(app, ids[0], now - timedelta(minutes=1))
    await set_next_check(app, ids[1], now - timedelta(hours=2))  # most overdue
    await set_next_check(app, ids[2], now + timedelta(minutes=1))  # not yet due
    await set_next_check(app, ids[3], now)  # due exactly now
    await client.post(f"/api/monitors/{ids[4]}/pause")  # paused: never due...
    await set_next_check(app, ids[4], now - timedelta(days=1))  # ...even with a due time

    async with sessionmaker_of(app)() as session:
        assert await due_monitor_ids(session, now=now, limit=10) == [ids[1], ids[0], ids[3]]
        assert await due_monitor_ids(session, now=now, limit=2) == [ids[1], ids[0]]


# --- ticks --------------------------------------------------------------------------


async def test_tick_checks_due_monitors_and_schedules_the_next_check(
    app_client: tuple[FastAPI, AsyncClient], site: StubWebsite
) -> None:
    app, client = app_client
    scheduler: Scheduler = app.state.scheduler
    first = await create(client)
    second = await create(client, "https://example.org/")

    await scheduler.tick()
    await idle(scheduler)
    for monitor in (first, second):
        runs = await runs_for(app, monitor["id"])
        assert [r.status for r in runs] == ["baseline"]
        detail = await get_json(client, f"/api/monitors/{monitor['id']}")
        assert datetime.fromisoformat(detail["next_check_at"]) == runs[0].started_at + timedelta(
            seconds=3600
        )

    # Nothing is due any more, so another tick does nothing.
    await scheduler.tick()
    await idle(scheduler)
    assert len(site.calls) == 2


async def test_tick_respects_the_concurrency_limit(
    app_client: tuple[FastAPI, AsyncClient], site: StubWebsite
) -> None:
    app, client = app_client
    scheduler: Scheduler = app.state.scheduler
    for i in range(5):
        await create(client, f"https://example.com/{i}")
    site.gate = asyncio.Event()

    await scheduler.tick()
    assert scheduler.running_checks == 2  # max_concurrent_checks=2
    await wait_until(fetches(site, 2))
    await scheduler.tick()  # full: starts nothing more
    await asyncio.sleep(0.1)
    assert len(site.calls) == 2

    site.gate.set()
    await idle(scheduler)
    await scheduler.tick()
    await idle(scheduler)
    await scheduler.tick()
    await idle(scheduler)
    assert sorted(site.calls) == sorted(f"https://example.com/{i}" for i in range(5))


async def test_tick_does_not_overlap_a_manual_check(
    app_client: tuple[FastAPI, AsyncClient], site: StubWebsite
) -> None:
    app, client = app_client
    scheduler: Scheduler = app.state.scheduler
    monitor = await create(client)
    site.gate = asyncio.Event()
    manual = asyncio.create_task(client.post(f"/api/monitors/{monitor['id']}/check"))
    await asyncio.wait_for(site.entered.wait(), timeout=5)

    await scheduler.tick()  # the monitor is due, but already being checked
    assert scheduler.running_checks == 0
    site.gate.set()
    assert (await asyncio.wait_for(manual, timeout=5)).json()["status"] == "baseline"
    assert len(site.calls) == 1


async def test_paused_monitor_is_not_checked(
    app_client: tuple[FastAPI, AsyncClient], site: StubWebsite
) -> None:
    app, client = app_client
    scheduler: Scheduler = app.state.scheduler
    monitor = await create(client)
    await client.post(f"/api/monitors/{monitor['id']}/pause")
    await scheduler.tick()
    await idle(scheduler)
    assert site.calls == []


async def test_missed_schedules_are_coalesced_into_one_check(
    app_client: tuple[FastAPI, AsyncClient], site: StubWebsite
) -> None:
    # Down for 10 days with a 1-hour interval: 240 missed checks -> just one.
    app, client = app_client
    scheduler: Scheduler = app.state.scheduler
    monitor = await create(client)
    await set_next_check(app, monitor["id"], utcnow() - timedelta(days=10))

    for _ in range(3):
        await scheduler.tick()
        await idle(scheduler)
    runs = await runs_for(app, monitor["id"])
    assert len(runs) == 1
    detail = await get_json(client, f"/api/monitors/{monitor['id']}")
    assert datetime.fromisoformat(detail["next_check_at"]) > utcnow() + timedelta(minutes=59)


async def test_permanent_failure_waits_for_the_next_interval(
    app_client: tuple[FastAPI, AsyncClient], site: StubWebsite
) -> None:
    app, client = app_client
    scheduler: Scheduler = app.state.scheduler
    monitor = await create(client)
    site.error = FetchError("http_error", "The website returned HTTP 404", http_status=404)
    await scheduler.tick()
    await idle(scheduler)
    detail = await get_json(client, f"/api/monitors/{monitor['id']}")
    assert detail["last_status"] == "failed"
    assert datetime.fromisoformat(detail["next_check_at"]) > utcnow() + timedelta(minutes=59)
    await scheduler.tick()  # not retried (a 404 does not go away by asking again)
    await idle(scheduler)
    assert len(site.calls) == 1


async def test_temporary_failure_is_retried_soon_but_not_at_once(
    app_client: tuple[FastAPI, AsyncClient], site: StubWebsite
) -> None:
    app, client = app_client
    scheduler: Scheduler = app.state.scheduler
    monitor = await create(client)
    site.error = FetchError("timeout", "The website took too long to respond")
    await scheduler.tick()
    await idle(scheduler)
    detail = await get_json(client, f"/api/monitors/{monitor['id']}")
    retry_at = datetime.fromisoformat(detail["next_check_at"])
    assert utcnow() + timedelta(seconds=40) < retry_at < utcnow() + timedelta(seconds=80)
    await scheduler.tick()  # not retried immediately (no hammering a failing site)
    await idle(scheduler)
    assert len(site.calls) == 1


async def test_unexpected_errors_do_not_stop_the_scheduler(
    app_client: tuple[FastAPI, AsyncClient],
    site: StubWebsite,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    app, client = app_client
    scheduler: Scheduler = app.state.scheduler
    await create(client)

    async def broken(monitor_id: int) -> None:
        raise RuntimeError("database exploded")

    monkeypatch.setattr(app.state.check_runner, "run_check", broken)
    await scheduler.tick()
    await idle(scheduler)
    assert "Scheduled check of monitor" in caplog.text

    def broken_sessionmaker() -> None:
        raise RuntimeError("no database")

    monkeypatch.setattr(scheduler, "_sessionmaker", broken_sessionmaker)
    await scheduler.tick()  # logged, not raised
    assert "could not query due monitors" in caplog.text

    monkeypatch.undo()
    await scheduler.tick()
    await idle(scheduler)
    assert len(site.calls) == 1  # works again


# --- the real loop: restart recovery, wake-up, shutdown --------------------------------


async def test_restart_recovery_checks_monitors_that_became_due_while_down(
    tmp_path: Path, site: StubWebsite
) -> None:
    async with running_app(tmp_path, site) as (app, client):  # scheduler off
        monitor = await create(client)
        await set_next_check(app, monitor["id"], utcnow() - timedelta(hours=5))
    assert site.calls == []

    async with running_app(
        tmp_path, site, scheduler_enabled=True, scheduler_poll_interval_seconds=600
    ) as (app, client):
        # The first tick runs at startup, not after the 10-minute poll interval.
        async def checked() -> bool:
            return len(await runs_for(app, monitor["id"])) == 1

        await wait_until(checked)
        await idle(app.state.scheduler)
        assert (await runs_for(app, monitor["id"]))[0].status == "baseline"


async def test_creating_a_monitor_wakes_the_scheduler(tmp_path: Path, site: StubWebsite) -> None:
    async with running_app(
        tmp_path, site, scheduler_enabled=True, scheduler_poll_interval_seconds=600
    ) as (app, client):
        await asyncio.sleep(0.1)  # the startup tick has run (nothing was due)
        monitor = await create(client)

        async def checked() -> bool:
            return len(await runs_for(app, monitor["id"])) == 1

        await wait_until(checked)  # well before the next 10-minute poll
        await idle(app.state.scheduler)


async def test_resume_wakes_the_scheduler(tmp_path: Path, site: StubWebsite) -> None:
    async with running_app(
        tmp_path, site, scheduler_enabled=True, scheduler_poll_interval_seconds=600
    ) as (app, client):
        monitor = await create(client)
        await client.post(f"/api/monitors/{monitor['id']}/pause")
        await idle(app.state.scheduler)
        before = len(await runs_for(app, monitor["id"]))
        await client.post(f"/api/monitors/{monitor['id']}/resume")

        async def checked_again() -> bool:
            return len(await runs_for(app, monitor["id"])) == before + 1

        await wait_until(checked_again)
        await idle(app.state.scheduler)


async def test_shutdown_lets_a_quick_check_finish(tmp_path: Path, site: StubWebsite) -> None:
    async with running_app(tmp_path, site, scheduler_enabled=True, shutdown_grace_seconds=5) as (
        app,
        client,
    ):
        site.gate = asyncio.Event()
        monitor = await create(client)
        await asyncio.wait_for(site.entered.wait(), timeout=5)
        asyncio.get_running_loop().call_later(0.2, site.gate.set)
    # Shutdown waited for the check instead of cutting it off.
    async with running_app(tmp_path, site) as (app, client):
        runs = await runs_for(app, monitor["id"])
        assert [r.status for r in runs] == ["baseline"]


async def test_shutdown_interrupts_a_slow_check_and_it_is_retried(
    tmp_path: Path, site: StubWebsite
) -> None:
    async with running_app(tmp_path, site, scheduler_enabled=True, shutdown_grace_seconds=0.1) as (
        app,
        client,
    ):
        site.gate = asyncio.Event()  # never released: the website hangs
        monitor = await create(client)
        await asyncio.wait_for(site.entered.wait(), timeout=5)

    async with running_app(tmp_path, site) as (app, client):
        runs = await runs_for(app, monitor["id"])
        assert [(r.status, r.error_code) for r in runs] == [("failed", "interrupted")]
        detail = await get_json(client, f"/api/monitors/{monitor['id']}")
        # Not a website failure, and still due (not pushed back an interval).
        assert detail["last_status"] == "pending"
        assert datetime.fromisoformat(detail["next_check_at"]) <= utcnow()

    site.gate = None
    async with running_app(tmp_path, site, scheduler_enabled=True) as (app, client):

        async def retried() -> bool:
            return len(await runs_for(app, monitor["id"])) == 2

        await wait_until(retried)
        await idle(app.state.scheduler)
        assert (await runs_for(app, monitor["id"]))[-1].status == "baseline"


async def test_wake_and_stop_are_safe_when_the_scheduler_is_off(
    app_client: tuple[FastAPI, AsyncClient], site: StubWebsite
) -> None:
    app, client = app_client
    scheduler: Scheduler = app.state.scheduler
    await create(client)  # due now
    scheduler.wake()  # no-op
    await scheduler.stop()
    await scheduler.tick()  # stopped: starts nothing
    await idle(scheduler)
    assert site.calls == []


async def test_manual_check_on_the_most_overdue_monitor_does_not_block_others(
    tmp_path: Path, site: StubWebsite
) -> None:
    async with running_app(tmp_path, site, max_concurrent_checks=1) as (app, client):
        scheduler: Scheduler = app.state.scheduler
        busy = await create(client, "https://example.com/busy")
        await create(client, "https://example.com/other")
        await set_next_check(app, busy["id"], utcnow() - timedelta(hours=1))  # most overdue
        site.gate = asyncio.Event()
        manual = asyncio.create_task(client.post(f"/api/monitors/{busy['id']}/check"))
        await asyncio.wait_for(site.entered.wait(), timeout=5)

        await scheduler.tick()  # one free slot: goes to the other monitor
        await wait_until(fetches(site, 2))
        assert site.calls == ["https://example.com/busy", "https://example.com/other"]
        site.gate.set()
        await asyncio.wait_for(manual, timeout=5)
        await idle(scheduler)


# --- stress: everything at once, then check the data still makes sense ------------------


class ChaoticWebsite(StubWebsite):
    """Random delays, random content changes, random failures; records any
    moment where two fetches of the same URL overlap."""

    def __init__(self, rng: random.Random) -> None:
        super().__init__()
        self.rng = rng
        self.active: dict[str, int] = {}
        self.overlaps: list[str] = []

    async def fetch(
        self, url: str, *, accept: Accept = "html", validators: Validators | None = None
    ) -> FetchResult:
        self.active[url] = self.active.get(url, 0) + 1
        if self.active[url] > 1:
            self.overlaps.append(url)
        try:
            await asyncio.sleep(self.rng.uniform(0, 0.02))
            roll = self.rng.random()
            if roll < 0.2:
                raise FetchError("timeout", "The website did not respond in time")
            self.body = page(f"Version {self.rng.randint(1, 3)}", url)
            return await super().fetch(url, accept=accept, validators=validators)
        finally:
            self.active[url] -= 1


async def test_stress_scheduler_with_concurrent_api_changes(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rng = random.Random(7)
    site = ChaoticWebsite(rng)
    async with running_app(tmp_path, site, max_concurrent_checks=4) as (app, client):
        scheduler: Scheduler = app.state.scheduler
        ids = [(await create(client, f"https://example.com/{i}"))["id"] for i in range(30)]

        async def random_api_call() -> None:
            monitor_id = rng.choice(ids)
            action = rng.choice(["pause", "resume", "url", "interval", "check", "delete", "get"])
            if action == "pause":
                await client.post(f"/api/monitors/{monitor_id}/pause")
            elif action == "resume":
                await client.post(f"/api/monitors/{monitor_id}/resume")
            elif action == "url":
                url = f"https://example.com/{monitor_id}/v{rng.randint(1, 3)}"
                await client.patch(f"/api/monitors/{monitor_id}", json={"url": url})
            elif action == "interval":
                seconds = rng.choice([300, 600, 3600])
                await client.patch(
                    f"/api/monitors/{monitor_id}", json={"check_interval_seconds": seconds}
                )
            elif action == "check":
                await client.post(f"/api/monitors/{monitor_id}/check")
            elif action == "delete" and rng.random() < 0.3:
                await client.delete(f"/api/monitors/{monitor_id}")
            else:
                await client.get(f"/api/monitors/{monitor_id}")

        for _round in range(8):
            async with sessionmaker_of(app)() as session:  # make everything due again
                await session.execute(
                    update(Monitor)
                    .where(Monitor.is_active.is_(True))
                    .values(next_check_at=utcnow() - timedelta(seconds=1))
                )
                await session.commit()

            async def drain() -> None:
                # Tick repeatedly (sometimes two at once) until nothing is due.
                for _ in range(12):
                    await asyncio.gather(scheduler.tick(), scheduler.tick())
                    await asyncio.sleep(0.03)

            await asyncio.gather(drain(), *[random_api_call() for _ in range(15)])
            await idle(scheduler)
        await idle(scheduler)

        async with sessionmaker_of(app)() as session:
            runs = list(await session.scalars(select(CheckRun)))
            monitors = list(await session.scalars(select(Monitor)))
            observations = {o.id: o for o in await session.scalars(select(Observation))}
            events = list(await session.scalars(select(ChangeEvent)))

    # The stress actually ran. Typically 110-165 runs; how many depends on how many
    # monitors the random calls pause or delete, so leave a wide margin.
    assert len(runs) > 60
    assert site.overlaps == [], "two checks of the same monitor ran at once"
    assert [r.id for r in runs if r.status == "running"] == []
    for run in runs:
        assert run.finished_at is not None
        if run.status == "failed":
            assert run.error_code and run.observation_id is None
        else:
            assert run.observation_id in observations
    for monitor in monitors:
        assert (monitor.next_check_at is None) == (not monitor.is_active), monitor.id
    for event in events:
        previous = observations[event.previous_observation_id]
        current = observations[event.current_observation_id]
        assert previous.monitor_id == current.monitor_id == event.monitor_id
        assert previous.url_revision == current.url_revision  # never across URL edits
        assert previous.content_hash != current.content_hash
        assert previous.id < current.id
    # Within one monitor and URL, consecutive saved versions always differ.
    by_key: dict[tuple[int, int], list[Observation]] = {}
    for obs in sorted(observations.values(), key=lambda o: o.id):
        by_key.setdefault((obs.monitor_id, obs.url_revision), []).append(obs)
    for versions in by_key.values():
        for older, newer in itertools.pairwise(versions):
            assert older.content_hash != newer.content_hash
    assert [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR] == []


async def test_simultaneous_ticks_still_respect_the_concurrency_limit(
    app_client: tuple[FastAPI, AsyncClient], site: StubWebsite
) -> None:
    app, client = app_client
    scheduler: Scheduler = app.state.scheduler
    for i in range(6):
        await create(client, f"https://example.com/{i}")
    site.gate = asyncio.Event()
    await asyncio.gather(scheduler.tick(), scheduler.tick(), scheduler.tick())
    assert scheduler.running_checks == 2  # max_concurrent_checks=2
    site.gate.set()
    await idle(scheduler)
