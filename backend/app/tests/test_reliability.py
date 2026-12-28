"""V2 reliability through the API and the scheduler: retries, Retry-After,
conditional requests (ETag / Last-Modified, 304), diagnostics, restarts."""

import asyncio
import random
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import text, update
from sqlalchemy.exc import IntegrityError

from app.db.base import utcnow
from app.db.models import ChangeEvent, CheckRun, Monitor, Observation
from app.services import checks as checks_module
from app.services.safe_fetcher import FetchError, Validators
from app.tests.test_checks import StubWebsite, count, get_json, page, ts
from app.tests.test_scheduler import idle, runs_for, sessionmaker_of, wait_until
from app.tests.test_scheduler import running_app as scheduler_app

URL = "https://example.com/news"
ETAG = '"v1"'
LAST_MODIFIED = "Wed, 21 Oct 2026 07:28:00 GMT"

TIMEOUT = FetchError("timeout", "The website did not respond in time")
UNAVAILABLE = FetchError("http_error", "The website returned HTTP 503", http_status=503)
NOT_FOUND = FetchError("http_error", "The website returned HTTP 404", http_status=404)


@asynccontextmanager
async def running_app(
    tmp_path: Path, site: StubWebsite, **overrides: Any
) -> AsyncIterator[tuple[FastAPI, AsyncClient]]:
    async with scheduler_app(tmp_path, site, **overrides) as (app, client):
        app.state.check_runner._jitter = lambda: 0.0  # exact retry times
        yield app, client


@pytest.fixture
def site() -> StubWebsite:
    return StubWebsite()


@pytest.fixture
async def app_client(
    tmp_path: Path, site: StubWebsite
) -> AsyncIterator[tuple[FastAPI, AsyncClient]]:
    async with running_app(tmp_path, site) as pair:
        yield pair


@pytest.fixture
def app(app_client: tuple[FastAPI, AsyncClient]) -> FastAPI:
    return app_client[0]


@pytest.fixture
def client(app_client: tuple[FastAPI, AsyncClient]) -> AsyncClient:
    return app_client[1]


async def create(client: AsyncClient, interval: int = 3600, url: str = URL) -> Any:
    response = await client.post(
        "/api/monitors", json={"name": "News", "url": url, "check_interval_seconds": interval}
    )
    assert response.status_code == 201, response.text
    return response.json()


async def check(client: AsyncClient, monitor_id: int) -> Any:
    response = await client.post(f"/api/monitors/{monitor_id}/check")
    assert response.status_code == 200, response.text
    return response.json()


async def monitor_row(app: FastAPI, monitor_id: int) -> Monitor:
    async with sessionmaker_of(app)() as session:
        monitor = await session.get(Monitor, monitor_id)
        assert monitor is not None
        return monitor


def seconds_between(later: str, earlier: str) -> float:
    return (ts(later) - ts(earlier)).total_seconds()


# --- retries -------------------------------------------------------------------------


async def test_a_temporary_failure_schedules_a_retry(
    client: AsyncClient, site: StubWebsite
) -> None:
    monitor = await create(client)
    site.error = TIMEOUT
    run = await check(client, monitor["id"])
    assert (run["status"], run["attempt"]) == ("failed", 1)
    assert run["failure_category"] == "timeout" and run["temporary_failure"] is True
    assert seconds_between(run["retry_at"], run["finished_at"]) == 60
    detail = await get_json(client, f"/api/monitors/{monitor['id']}")
    assert detail["retry_attempt"] == 1
    assert detail["next_check_at"] == run["retry_at"]


async def test_retries_back_off_then_give_way_to_the_regular_check(
    client: AsyncClient, site: StubWebsite
) -> None:
    monitor = await create(client)
    site.error = UNAVAILABLE
    first, second, third = [await check(client, monitor["id"]) for _ in range(3)]
    assert [r["attempt"] for r in (first, second, third)] == [1, 2, 3]
    assert seconds_between(first["retry_at"], first["finished_at"]) == 60
    assert seconds_between(second["retry_at"], second["finished_at"]) == 300
    assert third["retry_at"] is None  # 2 retries used: wait for the regular check
    detail = await get_json(client, f"/api/monitors/{monitor['id']}")
    assert detail["retry_attempt"] == 0
    assert seconds_between(detail["next_check_at"], third["started_at"]) == 3600
    # The next scheduled check is a fresh one (attempt 1) with its own retries.
    assert (await check(client, monitor["id"]))["attempt"] == 1


@pytest.mark.parametrize(("jitter", "delay"), [(1.0, 72), (-1.0, 48), (0.5, 66)])
async def test_retry_times_are_spread_by_jitter(
    client: AsyncClient, app: FastAPI, site: StubWebsite, jitter: float, delay: float
) -> None:
    app.state.check_runner._jitter = lambda: jitter
    monitor = await create(client)
    site.error = TIMEOUT
    run = await check(client, monitor["id"])
    assert seconds_between(run["retry_at"], run["finished_at"]) == pytest.approx(delay)


async def test_a_successful_retry_ends_the_retries(
    client: AsyncClient, app: FastAPI, site: StubWebsite
) -> None:
    monitor = await create(client)
    await check(client, monitor["id"])  # baseline
    site.error = TIMEOUT
    failed = await check(client, monitor["id"])
    site.error = None
    site.body = page("Version 2.0")
    retry = await check(client, monitor["id"])
    assert (retry["attempt"], retry["status"], retry["retry_at"]) == (2, "changed", None)
    detail = await get_json(client, f"/api/monitors/{monitor['id']}")
    assert detail["retry_attempt"] == 0 and detail["last_status"] == "changed"
    assert seconds_between(detail["next_check_at"], retry["started_at"]) == 3600
    # The failed attempt saved nothing; the change was reported exactly once.
    assert failed["observation_id"] is None
    assert await count(app, ChangeEvent) == 1 and await count(app, Observation) == 2


@pytest.mark.parametrize(
    ("error", "category"),
    [
        (NOT_FOUND, "client_error"),
        (FetchError("http_error", "HTTP 403", http_status=403), "client_error"),
        (FetchError("http_error", "HTTP 501", http_status=501), "server_error"),
        (FetchError("blocked_destination", "Blocked"), "blocked"),
        (FetchError("tls_error", "Bad certificate"), "tls"),
        (FetchError("dns_error", "Not found"), "dns"),
        (FetchError("invalid_url", "Bad URL"), "blocked"),
        (FetchError("too_many_redirects", "Loops"), "redirect"),
        (FetchError("response_too_large", "Big"), "too_large"),
        (FetchError("unsupported_content_type", "PDF"), "content_type"),
        (FetchError("internal_error", "Bug"), "internal"),
    ],
)
async def test_permanent_failures_are_not_retried(
    client: AsyncClient, site: StubWebsite, error: FetchError, category: str
) -> None:
    monitor = await create(client)
    site.error = error
    run = await check(client, monitor["id"])
    assert run["retry_at"] is None
    assert run["failure_category"] == category and run["temporary_failure"] is False
    detail = await get_json(client, f"/api/monitors/{monitor['id']}")
    assert detail["retry_attempt"] == 0
    assert seconds_between(detail["next_check_at"], run["started_at"]) == 3600


@pytest.mark.parametrize(
    ("error", "category"),
    [
        (TIMEOUT, "timeout"),
        (FetchError("connect_error", "Refused"), "connection"),
        (FetchError("dns_timeout", "Slow DNS"), "dns"),
        (FetchError("bad_response", "Cut off"), "invalid_response"),
        (FetchError("http_error", "HTTP 429", http_status=429), "rate_limited"),
        (FetchError("http_error", "HTTP 500", http_status=500), "server_error"),
        (FetchError("http_error", "HTTP 502", http_status=502), "server_error"),
        (UNAVAILABLE, "server_error"),
        (FetchError("http_error", "HTTP 504", http_status=504), "server_error"),
    ],
)
async def test_temporary_failures_are_retried(
    client: AsyncClient, site: StubWebsite, error: FetchError, category: str
) -> None:
    monitor = await create(client)
    site.error = error
    run = await check(client, monitor["id"])
    assert run["retry_at"] is not None
    assert run["failure_category"] == category and run["temporary_failure"] is True


async def test_extraction_failures_are_not_retried(client: AsyncClient, site: StubWebsite) -> None:
    response = await client.post(
        "/api/monitors",
        json={
            "name": "Kettle",
            "url": URL,
            "check_interval_seconds": 3600,
            "extraction_mode": "html_css_selector",
            "extraction_expression": "#price",
        },
    )
    monitor = response.json()
    run = await check(client, monitor["id"])  # nothing matches #price
    assert (run["error_code"], run["failure_category"], run["retry_at"]) == (
        "no_matches",
        "no_matches",
        None,
    )


async def test_retry_after_is_honored_and_recorded(client: AsyncClient, site: StubWebsite) -> None:
    monitor = await create(client)
    site.error = FetchError("http_error", "HTTP 429", http_status=429, retry_after_seconds=900)
    run = await check(client, monitor["id"])
    assert run["retry_after_seconds"] == 900
    assert seconds_between(run["retry_at"], run["finished_at"]) == 900


async def test_a_short_retry_after_does_not_shorten_the_backoff(
    client: AsyncClient, site: StubWebsite
) -> None:
    monitor = await create(client)
    site.error = FetchError("http_error", "HTTP 503", http_status=503, retry_after_seconds=5)
    run = await check(client, monitor["id"])
    assert seconds_between(run["retry_at"], run["finished_at"]) == 60


async def test_a_retry_never_comes_after_the_regular_check(
    client: AsyncClient, site: StubWebsite
) -> None:
    monitor = await create(client, interval=600)
    site.error = FetchError("http_error", "HTTP 429", http_status=429, retry_after_seconds=3600)
    run = await check(client, monitor["id"])
    assert run["retry_at"] is None and run["retry_after_seconds"] == 3600
    detail = await get_json(client, f"/api/monitors/{monitor['id']}")
    assert detail["retry_attempt"] == 0
    assert seconds_between(detail["next_check_at"], run["started_at"]) == 600


async def test_pausing_drops_a_pending_retry(client: AsyncClient, site: StubWebsite) -> None:
    monitor = await create(client)
    site.error = TIMEOUT
    await check(client, monitor["id"])
    paused = (await client.post(f"/api/monitors/{monitor['id']}/pause")).json()
    assert (paused["retry_attempt"], paused["next_check_at"]) == (0, None)
    resumed = (await client.post(f"/api/monitors/{monitor['id']}/resume")).json()
    assert resumed["retry_attempt"] == 0
    assert (await check(client, monitor["id"]))["attempt"] == 1


@pytest.mark.parametrize(
    "edit",
    [
        {"url": "https://example.com/other"},
        {"extraction_mode": "html_css_selector", "extraction_expression": "p"},
        {"check_interval_seconds": 7200},
    ],
)
async def test_editing_drops_a_pending_retry(
    client: AsyncClient, site: StubWebsite, edit: dict[str, Any]
) -> None:
    monitor = await create(client)
    site.error = TIMEOUT
    await check(client, monitor["id"])
    response = await client.patch(f"/api/monitors/{monitor['id']}", json=edit)
    assert response.status_code == 200, response.text
    assert response.json()["retry_attempt"] == 0


async def test_a_check_paused_while_running_schedules_no_retry(
    client: AsyncClient, app: FastAPI, site: StubWebsite
) -> None:
    monitor = await create(client)
    site.error = TIMEOUT
    site.gate = asyncio.Event()
    site.entered.clear()
    task = asyncio.create_task(check(client, monitor["id"]))
    await site.entered.wait()
    await client.post(f"/api/monitors/{monitor['id']}/pause")
    site.gate.set()
    run = await task
    assert run["status"] == "failed" and run["retry_at"] is None
    stored = await monitor_row(app, monitor["id"])
    assert (stored.retry_attempt, stored.next_check_at) == (0, None)


async def test_the_scheduler_runs_retries(tmp_path: Path, site: StubWebsite) -> None:
    async with running_app(tmp_path, site) as (app, client):
        monitor = await create(client)
        site.error = TIMEOUT
        scheduler = app.state.scheduler
        await scheduler.tick()
        await idle(scheduler)
        await scheduler.tick()  # the retry is not due yet
        await idle(scheduler)
        assert len(site.calls) == 1
        # Time passes: the retry is due and the scheduler picks it up.
        await move_due(app, monitor["id"])
        site.error = None
        await scheduler.tick()
        await idle(scheduler)
        runs = await runs_for(app, monitor["id"])
        assert [(r.attempt, r.status) for r in runs] == [(1, "failed"), (2, "baseline")]


async def move_due(app: FastAPI, monitor_id: int) -> None:
    async with sessionmaker_of(app)() as session:
        await session.execute(
            update(Monitor)
            .where(Monitor.id == monitor_id)
            .values(next_check_at=utcnow() - timedelta(seconds=1))
        )
        await session.commit()


async def test_retry_state_survives_a_restart(tmp_path: Path, site: StubWebsite) -> None:
    async with running_app(tmp_path, site) as (app, client):
        monitor = await create(client)
        site.error = TIMEOUT
        first = await check(client, monitor["id"])
    async with running_app(tmp_path, site) as (app, client):
        detail = await get_json(client, f"/api/monitors/{monitor['id']}")
        assert detail["retry_attempt"] == 1
        assert detail["next_check_at"] == first["retry_at"]  # the plan was kept
        await move_due(app, monitor["id"])
    site.error = None
    async with running_app(
        tmp_path, site, scheduler_enabled=True, scheduler_poll_interval_seconds=600
    ) as (app, client):
        # The startup tick finds the retry that became due while the backend was down.
        async def retried() -> bool:
            return len(await runs_for(app, monitor["id"])) == 2

        await wait_until(retried)
        await idle(app.state.scheduler)
        runs = await runs_for(app, monitor["id"])
        assert [(r.attempt, r.status) for r in runs] == [(1, "failed"), (2, "baseline")]


async def test_a_restart_during_a_retry_keeps_it_due(tmp_path: Path, site: StubWebsite) -> None:
    async with running_app(tmp_path, site) as (app, client):
        monitor = await create(client)
        site.error = TIMEOUT
        await check(client, monitor["id"])
        await move_due(app, monitor["id"])
        due_at = (await monitor_row(app, monitor["id"])).next_check_at
        site.error = None
        site.gate = asyncio.Event()  # the retry hangs ...
        site.entered.clear()
        retry = asyncio.create_task(app.state.check_runner.run_check(monitor["id"]))
        await site.entered.wait()
        retry.cancel()  # ... and the backend stops (shutdown cancels running checks)
        with pytest.raises(asyncio.CancelledError):
            await retry
    site.gate = None
    async with running_app(tmp_path, site) as (app, client):
        runs = await runs_for(app, monitor["id"])
        assert [(r.attempt, r.error_code) for r in runs] == [(1, "timeout"), (2, "interrupted")]
        stored = await monitor_row(app, monitor["id"])
        assert stored.retry_attempt == 1 and stored.next_check_at == due_at  # still due
        assert (await check(client, monitor["id"]))["attempt"] == 2


async def test_many_failing_monitors_retry_at_spread_times(
    client: AsyncClient, app: FastAPI, site: StubWebsite
) -> None:
    rng = random.Random(7)
    app.state.check_runner._jitter = lambda: rng.uniform(-1.0, 1.0)
    site.error = TIMEOUT
    retries = []
    for i in range(8):
        monitor = await create(client, url=f"https://example.com/{i}")
        run = await check(client, monitor["id"])
        retries.append(seconds_between(run["retry_at"], run["finished_at"]))
    assert all(48 <= delay <= 72 for delay in retries)
    assert len({round(delay, 3) for delay in retries}) > 1


# --- conditional requests ------------------------------------------------------------


async def test_validators_are_stored_and_a_304_is_unchanged(
    client: AsyncClient, app: FastAPI, site: StubWebsite
) -> None:
    site.etag = ETAG
    site.last_modified = "Wed, 21 Oct 2026 07:28:00 GMT"
    monitor = await create(client)
    baseline = await check(client, monitor["id"])
    assert site.validators == [None]  # nothing stored yet
    stored = await monitor_row(app, monitor["id"])
    assert (stored.http_etag, stored.http_last_modified, stored.http_validators_url) == (
        ETAG,
        "Wed, 21 Oct 2026 07:28:00 GMT",
        URL,
    )

    run = await check(client, monitor["id"])
    assert site.validators[1] == Validators(URL, ETAG, "Wed, 21 Oct 2026 07:28:00 GMT")
    assert (run["status"], run["not_modified"], run["http_status_code"]) == (
        "unchanged",
        True,
        304,
    )
    assert run["observation_id"] == baseline["observation_id"]
    assert await count(app, Observation) == 1
    detail = await get_json(client, f"/api/monitors/{monitor['id']}")
    assert detail["last_status"] == "unchanged" and detail["last_success_at"] is not None


async def test_a_304_can_update_the_stored_date(
    client: AsyncClient, app: FastAPI, site: StubWebsite
) -> None:
    site.etag, site.last_modified = ETAG, "Wed, 21 Oct 2026 07:28:00 GMT"
    monitor = await create(client)
    await check(client, monitor["id"])
    site.last_modified = "Thu, 22 Oct 2026 07:28:00 GMT"
    assert (await check(client, monitor["id"]))["not_modified"] is True
    stored = await monitor_row(app, monitor["id"])
    assert (stored.http_etag, stored.http_last_modified) == (ETAG, site.last_modified)


async def test_a_new_etag_with_the_same_text_is_unchanged(
    client: AsyncClient, app: FastAPI, site: StubWebsite
) -> None:
    site.etag = ETAG
    monitor = await create(client)
    await check(client, monitor["id"])
    site.etag = '"v2"'  # e.g. a server that changes ETags on every deploy
    run = await check(client, monitor["id"])
    assert (run["status"], run["not_modified"]) == ("unchanged", False)
    assert (await monitor_row(app, monitor["id"])).http_etag == '"v2"'
    assert await count(app, ChangeEvent) == 0


async def test_a_new_etag_with_new_text_is_a_change(client: AsyncClient, site: StubWebsite) -> None:
    site.etag = ETAG
    monitor = await create(client)
    await check(client, monitor["id"])
    site.etag, site.body = '"v2"', page("Version 2.0")
    assert (await check(client, monitor["id"]))["status"] == "changed"


async def test_a_response_without_validators_clears_them(
    client: AsyncClient, app: FastAPI, site: StubWebsite
) -> None:
    site.etag = ETAG
    monitor = await create(client)
    await check(client, monitor["id"])
    site.etag = None
    await check(client, monitor["id"])
    stored = await monitor_row(app, monitor["id"])
    assert (stored.http_etag, stored.http_validators_url) == (None, None)
    await check(client, monitor["id"])
    assert site.validators[-1] is None


async def test_a_failed_check_keeps_the_validators(
    client: AsyncClient, app: FastAPI, site: StubWebsite
) -> None:
    site.etag = ETAG
    monitor = await create(client)
    await check(client, monitor["id"])
    site.error = NOT_FOUND
    await check(client, monitor["id"])
    site.error = None
    assert (await check(client, monitor["id"]))["not_modified"] is True


@pytest.mark.parametrize(
    "edit",
    [
        {"url": "https://example.com/other"},
        {"extraction_mode": "html_css_selector", "extraction_expression": "p"},
    ],
)
async def test_changing_what_is_watched_forgets_the_validators(
    client: AsyncClient, app: FastAPI, site: StubWebsite, edit: dict[str, Any]
) -> None:
    site.etag = ETAG
    monitor = await create(client)
    await check(client, monitor["id"])
    await client.patch(f"/api/monitors/{monitor['id']}", json=edit)
    stored = await monitor_row(app, monitor["id"])
    assert (stored.http_etag, stored.http_validators_url) == (None, None)
    run = await check(client, monitor["id"])
    assert site.validators[-1] is None
    assert run["status"] == "baseline" and run["not_modified"] is False


async def test_validators_are_not_sent_for_text_made_by_older_rules(
    client: AsyncClient, app: FastAPI, site: StubWebsite
) -> None:
    site.etag = ETAG
    monitor = await create(client)
    await check(client, monitor["id"])
    async with sessionmaker_of(app)() as session:
        await session.execute(text("UPDATE observations SET extractor_version = '0'"))
        await session.commit()
    run = await check(client, monitor["id"])
    assert site.validators[-1] is None  # the text must be made again by today's rules
    assert run["status"] == "baseline"


async def test_validators_are_not_sent_without_a_saved_text(
    client: AsyncClient, app: FastAPI, site: StubWebsite
) -> None:
    monitor = await create(client)
    async with sessionmaker_of(app)() as session:
        await session.execute(
            update(Monitor)
            .where(Monitor.id == monitor["id"])
            .values(http_etag=ETAG, http_validators_url=URL)
        )
        await session.commit()
    site.etag = ETAG
    run = await check(client, monitor["id"])
    assert site.validators == [None] and run["status"] == "baseline"


async def test_an_unexpected_304_fails_and_forgets_the_validators(
    client: AsyncClient, app: FastAPI, site: StubWebsite, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Validators sent although no saved text applies (only possible through a race).
    async def always(*_args: object) -> Validators:
        return Validators(URL, ETAG)

    monkeypatch.setattr(checks_module, "_usable_validators", always)
    site.etag = ETAG
    monitor = await create(client)
    async with sessionmaker_of(app)() as session:  # validators from an earlier response
        await session.execute(
            update(Monitor)
            .where(Monitor.id == monitor["id"])
            .values(http_etag=ETAG, http_last_modified=LAST_MODIFIED, http_validators_url=URL)
        )
        await session.commit()
    run = await check(client, monitor["id"])
    assert (run["status"], run["error_code"]) == ("failed", "bad_response")
    assert "not modified" in run["error_message"]
    row = await monitor_row(app, monitor["id"])
    assert (row.http_etag, row.http_last_modified, row.http_validators_url) == (None, None, None)
    assert await count(app, Observation) == 0


async def test_a_304_on_a_retry_ends_the_retries(
    client: AsyncClient, app: FastAPI, site: StubWebsite
) -> None:
    site.etag = ETAG
    monitor = await create(client)
    await check(client, monitor["id"])
    site.error = TIMEOUT
    await check(client, monitor["id"])
    site.error = None
    run = await check(client, monitor["id"])
    assert (run["attempt"], run["not_modified"], run["status"]) == (2, True, "unchanged")
    assert (await monitor_row(app, monitor["id"])).retry_attempt == 0


async def test_a_selector_monitor_uses_validators_too(
    client: AsyncClient, site: StubWebsite
) -> None:
    site.etag = ETAG
    site.body = b"<html><body><p id=price>$10</p></body></html>"
    response = await client.post(
        "/api/monitors",
        json={
            "name": "Kettle",
            "url": URL,
            "check_interval_seconds": 3600,
            "extraction_mode": "html_css_selector",
            "extraction_expression": "#price",
        },
    )
    monitor = response.json()
    await check(client, monitor["id"])
    assert (await check(client, monitor["id"]))["not_modified"] is True


async def test_previews_never_send_validators(client: AsyncClient, site: StubWebsite) -> None:
    site.etag = ETAG
    monitor = await create(client)
    await check(client, monitor["id"])
    response = await client.post("/api/monitors/preview", json={"url": URL})
    assert response.status_code == 200
    assert site.validators[-1] is None


# --- diagnostics and the database ------------------------------------------------------


async def test_check_history_shows_the_diagnostics(client: AsyncClient, site: StubWebsite) -> None:
    site.etag = ETAG
    monitor = await create(client)
    await check(client, monitor["id"])
    await check(client, monitor["id"])
    site.error = TIMEOUT
    await check(client, monitor["id"])
    items = (await get_json(client, f"/api/monitors/{monitor['id']}/checks"))["items"]
    newest, not_modified, baseline = items
    assert newest["attempt"] == 1 and newest["retry_at"] is not None
    assert newest["failure_category"] == "timeout"
    assert not_modified["not_modified"] is True and not_modified["failure_category"] is None
    assert not_modified["temporary_failure"] is None
    assert baseline["not_modified"] is False and baseline["retry_after_seconds"] is None
    text_of_history = str(items)
    assert "Traceback" not in text_of_history and "127.0.0.1" not in text_of_history


@pytest.mark.parametrize(
    ("sql", "why"),
    [
        ("UPDATE monitors SET retry_attempt = -1", "negative retry count"),
        ("UPDATE check_runs SET attempt = 0", "attempt numbers start at 1"),
    ],
)
async def test_database_refuses_impossible_retry_state(
    client: AsyncClient, app: FastAPI, sql: str, why: str
) -> None:
    monitor = await create(client)
    await check(client, monitor["id"])
    async with sessionmaker_of(app)() as session:
        with pytest.raises(IntegrityError):
            await session.execute(text(sql))


async def test_v1_runs_read_as_first_attempts(client: AsyncClient, app: FastAPI) -> None:
    # Rows written without the new columns (as V1 did) get V1's meaning.
    monitor = await create(client)
    async with sessionmaker_of(app)() as session:
        await session.execute(
            text(
                "INSERT INTO check_runs (monitor_id, started_at, status) "
                "VALUES (:m, '2026-12-01 10:00:00.000000', 'failed')"
            ),
            {"m": monitor["id"]},
        )
        await session.commit()
        run = (await runs_for(app, monitor["id"]))[0]
    assert (run.attempt, run.not_modified, run.retry_at) == (1, False, None)
    assert isinstance(run, CheckRun)
