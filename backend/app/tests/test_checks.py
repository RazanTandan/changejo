"""Check orchestration and persistence: baseline, unchanged, changed, failed,
history endpoints, overlap protection, and edits/deletes during a check.

The website is a stub fetcher (no network); everything else is real: the
API, the check service, migrations, and SQLite.
"""

import asyncio
from collections.abc import AsyncIterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, inspect, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import ChangeEvent, CheckRun, CheckRunStatus, Monitor, Observation
from app.main import create_app
from app.services import checks as checks_module
from app.services import history as history_service
from app.services.address_policy import AddressPolicy
from app.services.checks import CheckRunner, recover_interrupted_runs
from app.services.extraction_config import FULL_PAGE
from app.services.safe_fetcher import (
    Accept,
    FetchError,
    FetchLimits,
    FetchResult,
    SafeFetcher,
    Validators,
)
from app.tests.conftest import make_settings


def page(*paragraphs: str) -> bytes:
    body = "".join(f"<p>{p}</p>" for p in paragraphs)
    return f"<html><head><title>T</title></head><body>{body}</body></html>".encode()


class StubWebsite(SafeFetcher):
    """A fake website. Set ``body`` or ``error``; set ``gate`` to hold a fetch
    open until the test releases it (to act while a check is in progress)."""

    def __init__(self) -> None:
        super().__init__(FetchLimits(), AddressPolicy())
        self.body = page("Version 1.0", "Stable release")
        self.error: BaseException | None = None
        self.gate: asyncio.Event | None = None
        self.entered = asyncio.Event()
        self.calls: list[str] = []
        self.accepts: list[str] = []  # what each fetch asked for ("html" or "json")
        self.content_type = "text/html"
        # Conditional requests: the ETag / Last-Modified this "website" sends,
        # and the validators each fetch was given.
        self.etag: str | None = None
        self.last_modified: str | None = None
        self.validators: list[Validators | None] = []

    async def fetch(
        self, url: str, *, accept: Accept = "html", validators: Validators | None = None
    ) -> FetchResult:
        self.calls.append(url)
        self.accepts.append(accept)
        self.validators.append(validators)
        self.entered.set()
        if self.gate is not None:
            await self.gate.wait()
        if self.error is not None:
            raise self.error
        if (
            validators is not None
            and validators.url == url
            and self.etag is not None
            and validators.etag == self.etag
        ):
            return FetchResult(
                requested_url=url,
                final_url=url,
                status_code=304,
                content_type=None,
                charset=None,
                body=b"",
                response_bytes=0,
                redirect_count=0,
                duration_ms=1,
                not_modified=True,
                etag=self.etag,
                last_modified=self.last_modified,
            )
        return FetchResult(
            requested_url=url,
            final_url=url,
            status_code=200,
            content_type=self.content_type,
            charset="utf-8",
            body=self.body,
            response_bytes=len(self.body),
            redirect_count=0,
            duration_ms=1,
            etag=self.etag,
            last_modified=self.last_modified,
        )


@pytest.fixture
def site() -> StubWebsite:
    return StubWebsite()


@pytest.fixture
async def app(tmp_path: Path, site: StubWebsite) -> AsyncIterator[FastAPI]:
    application = create_app(make_settings(tmp_path), fetcher=site)
    async with application.router.lifespan_context(application):
        yield application


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as http_client:
        yield http_client


async def create(client: AsyncClient, url: str = "https://example.com/news") -> dict[str, Any]:
    response = await client.post(
        "/api/monitors", json={"name": "News", "url": url, "check_interval_seconds": 3600}
    )
    assert response.status_code == 201, response.text
    data: dict[str, Any] = response.json()
    return data


async def check(client: AsyncClient, monitor_id: int, expected: int = 200) -> dict[str, Any]:
    response = await client.post(f"/api/monitors/{monitor_id}/check")
    assert response.status_code == expected, response.text
    data: dict[str, Any] = response.json()
    return data


async def get_json(client: AsyncClient, path: str) -> Any:
    response = await client.get(path)
    assert response.status_code == 200, response.text
    return response.json()


async def count(app: FastAPI, model: type[Any]) -> int:
    sessionmaker: async_sessionmaker[AsyncSession] = app.state.sessionmaker
    async with sessionmaker() as session:
        return await session.scalar(select(func.count()).select_from(model)) or 0


def ts(value: str) -> datetime:
    return datetime.fromisoformat(value)


# --- baseline / unchanged / changed / failed ------------------------------------


async def test_first_check_creates_baseline_without_change(
    client: AsyncClient, app: FastAPI
) -> None:
    monitor = await create(client)
    run = await check(client, monitor["id"])
    assert run["status"] == "baseline"
    assert run["http_status_code"] == 200 and run["error_code"] is None
    assert run["observation_id"] is not None
    assert run["finished_at"] is not None and run["duration_ms"] >= 0

    detail = await get_json(client, f"/api/monitors/{monitor['id']}")
    assert detail["last_status"] == "unchanged"
    assert detail["last_success_at"] is not None
    assert detail["last_attempt_at"] == run["started_at"]
    # Next check: one interval after this check started.
    assert ts(detail["next_check_at"]) == ts(run["started_at"]) + timedelta(seconds=3600)

    observation = await get_json(client, f"/api/observations/{run['observation_id']}")
    assert observation["extracted_text"] == "Version 1.0\n\nStable release"
    assert observation["url_revision"] == 1
    assert await count(app, ChangeEvent) == 0


async def test_identical_second_check_is_unchanged(client: AsyncClient, app: FastAPI) -> None:
    monitor = await create(client)
    baseline = await check(client, monitor["id"])
    second = await check(client, monitor["id"])
    assert second["status"] == "unchanged"
    assert second["observation_id"] == baseline["observation_id"]  # confirmed, not copied
    assert await count(app, Observation) == 1
    assert await count(app, ChangeEvent) == 0


async def test_formatting_only_difference_is_unchanged(
    client: AsyncClient, site: StubWebsite
) -> None:
    monitor = await create(client)
    await check(client, monitor["id"])
    site.body = (
        b"<html><body>\r\n<p>Version   1.0</p>\n\n\n<p>Stable&nbsp;release</p></body></html>"
    )
    assert (await check(client, monitor["id"]))["status"] == "unchanged"


async def test_changed_text_creates_observation_and_change_with_diff(
    client: AsyncClient, site: StubWebsite, app: FastAPI
) -> None:
    monitor = await create(client)
    baseline = await check(client, monitor["id"])
    site.body = page("Version 1.1", "Stable release")
    changed = await check(client, monitor["id"])
    assert changed["status"] == "changed"
    assert changed["observation_id"] != baseline["observation_id"]
    assert (await get_json(client, f"/api/monitors/{monitor['id']}"))["last_status"] == "changed"

    changes = await get_json(client, f"/api/monitors/{monitor['id']}/changes")
    assert changes["total"] == 1
    summary = changes["items"][0]
    assert "diff_text" not in summary  # lists stay small
    assert summary["previous_observation_id"] == baseline["observation_id"]
    assert summary["current_observation_id"] == changed["observation_id"]
    assert (summary["added_lines"], summary["removed_lines"]) == (1, 1)

    detail = await get_json(client, f"/api/changes/{summary['id']}")
    assert "-Version 1.0" in detail["diff_text"] and "+Version 1.1" in detail["diff_text"]
    assert detail["previous_observation"]["extracted_text"].startswith("Version 1.0")
    assert detail["current_observation"]["extracted_text"].startswith("Version 1.1")
    assert detail["monitor_name"] == "News"
    assert detail["diff_truncated"] is False and detail["diff_approximate"] is False

    # The next identical check compares with the *new* text.
    assert (await check(client, monitor["id"]))["status"] == "unchanged"
    assert await count(app, Observation) == 2


async def test_failed_fetch_keeps_last_good_text(
    client: AsyncClient, site: StubWebsite, app: FastAPI
) -> None:
    monitor = await create(client)
    baseline = await check(client, monitor["id"])
    before = await get_json(client, f"/api/monitors/{monitor['id']}")

    site.error = FetchError("http_error", "The website returned HTTP 503", http_status=503)
    failed = await check(client, monitor["id"])
    assert failed["status"] == "failed"
    assert failed["error_code"] == "http_error"
    assert failed["error_message"] == "The website returned HTTP 503"
    assert failed["http_status_code"] == 503
    assert failed["observation_id"] is None

    after = await get_json(client, f"/api/monitors/{monitor['id']}")
    assert after["last_status"] == "failed"
    assert after["last_error"] == "The website returned HTTP 503"
    assert after["last_success_at"] == before["last_success_at"]  # not erased
    assert after["next_check_at"] is not None  # retried at the normal interval
    observation = await get_json(client, f"/api/observations/{baseline['observation_id']}")
    assert observation["extracted_text"] == "Version 1.0\n\nStable release"
    assert await count(app, Observation) == 1

    # Recovery: same text as the baseline -> unchanged, and the error clears.
    site.error = None
    assert (await check(client, monitor["id"]))["status"] == "unchanged"
    recovered = await get_json(client, f"/api/monitors/{monitor['id']}")
    assert recovered["last_status"] == "unchanged" and recovered["last_error"] is None


async def test_failure_before_any_success_stays_without_baseline(
    client: AsyncClient, site: StubWebsite, app: FastAPI
) -> None:
    monitor = await create(client)
    site.error = FetchError("timeout", "The website took too long to respond")
    assert (await check(client, monitor["id"]))["status"] == "failed"
    site.error = None
    assert (await check(client, monitor["id"]))["status"] == "baseline"


async def test_unexpected_error_is_recorded_without_leaking_details(
    client: AsyncClient, site: StubWebsite
) -> None:
    monitor = await create(client)
    site.error = RuntimeError("C:\\secret\\path token=abc")
    run = await check(client, monitor["id"])
    assert run["status"] == "failed"
    assert run["error_code"] == "internal_error"
    assert "secret" not in run["error_message"] and "token" not in run["error_message"]


async def test_long_error_message_is_bounded(client: AsyncClient, site: StubWebsite) -> None:
    monitor = await create(client)
    site.error = FetchError("bad_response", "x" * 5000)
    run = await check(client, monitor["id"])
    assert len(run["error_message"]) == 500


async def test_change_is_saved_atomically(
    client: AsyncClient, site: StubWebsite, app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    monitor = await create(client)
    await check(client, monitor["id"])
    site.body = page("Version 2.0")

    class BrokenChangeEvent(ChangeEvent):
        def __init__(self, **kwargs: Any) -> None:
            kwargs["diff_text"] = None  # NOT NULL column: the insert fails
            super().__init__(**kwargs)

    monkeypatch.setattr(checks_module, "ChangeEvent", BrokenChangeEvent)
    run = await check(client, monitor["id"])
    # The new observation was rolled back together with the failed change event.
    assert run["status"] == "failed" and run["error_code"] == "internal_error"
    assert await count(app, Observation) == 1
    assert await count(app, ChangeEvent) == 0
    detail = await get_json(client, f"/api/monitors/{monitor['id']}")
    assert detail["last_status"] == "failed"

    monkeypatch.undo()
    assert (await check(client, monitor["id"]))["status"] == "changed"


async def test_truncated_text_is_flagged(tmp_path: Path, site: StubWebsite) -> None:
    application = create_app(make_settings(tmp_path, max_extracted_text_chars=1_000), fetcher=site)
    site.body = page(*[f"Paragraph {i} " + "z" * 50 for i in range(100)])
    async with application.router.lifespan_context(application):
        transport = ASGITransport(app=application, raise_app_exceptions=False)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            monitor = await create(client)
            run = await check(client, monitor["id"])
            observation = await get_json(client, f"/api/observations/{run['observation_id']}")
    assert observation["text_truncated"] is True
    assert observation["text_length"] <= 1_000


async def test_extractor_version_change_starts_new_baseline(
    client: AsyncClient, site: StubWebsite, monkeypatch: pytest.MonkeyPatch
) -> None:
    monitor = await create(client)
    await check(client, monitor["id"])
    # New extraction rules: text differs, but the page did not change.
    monkeypatch.setattr("app.services.content.EXTRACTOR_VERSION", "test-2")
    site.body = page("Version 1.0", "Stable release", "Text the old rules ignored")
    assert (await check(client, monitor["id"]))["status"] == "baseline"


# --- URL edits, pause, delete ----------------------------------------------------


async def test_url_edit_starts_new_baseline(
    client: AsyncClient, site: StubWebsite, app: FastAPI
) -> None:
    monitor = await create(client)
    await check(client, monitor["id"])
    response = await client.patch(
        f"/api/monitors/{monitor['id']}", json={"url": "https://example.com/other"}
    )
    assert response.status_code == 200
    site.body = page("A completely different page")
    run = await check(client, monitor["id"])
    assert run["status"] == "baseline"  # not compared with the old URL's text
    assert site.calls[-1] == "https://example.com/other"
    assert await count(app, ChangeEvent) == 0
    observations = await get_json(client, f"/api/monitors/{monitor['id']}/observations")
    assert [o["url_revision"] for o in observations["items"]] == [2, 1]  # old history kept


async def test_paused_monitor_cannot_be_checked(
    client: AsyncClient, site: StubWebsite, app: FastAPI
) -> None:
    monitor = await create(client)
    await client.post(f"/api/monitors/{monitor['id']}/pause")
    error = await check(client, monitor["id"], expected=409)
    assert error["code"] == "monitor_paused"
    assert site.calls == [] and await count(app, CheckRun) == 0


async def test_unknown_monitor_check_is_404(client: AsyncClient) -> None:
    assert (await check(client, 999, expected=404))["code"] == "not_found"


async def test_delete_removes_all_history(
    client: AsyncClient, site: StubWebsite, app: FastAPI
) -> None:
    monitor = await create(client)
    other = await create(client, "https://example.org/")
    await check(client, monitor["id"])
    site.body = page("Changed")
    await check(client, monitor["id"])
    await check(client, other["id"])
    assert (await client.delete(f"/api/monitors/{monitor['id']}")).status_code == 204
    # Only the other monitor's history remains.
    assert await count(app, CheckRun) == 1
    assert await count(app, Observation) == 1
    assert await count(app, ChangeEvent) == 0
    assert (await client.get(f"/api/monitors/{monitor['id']}/checks")).status_code == 404


# --- overlap and changes during a check -------------------------------------------


async def start_held_check(
    client: AsyncClient, site: StubWebsite, monitor_id: int
) -> asyncio.Task[Any]:
    """Start a check whose fetch waits until ``site.gate`` is set."""
    site.gate = asyncio.Event()
    site.entered.clear()
    task = asyncio.create_task(client.post(f"/api/monitors/{monitor_id}/check"))
    await asyncio.wait_for(site.entered.wait(), timeout=5)
    return task


async def test_same_monitor_cannot_be_checked_twice_at_once(
    client: AsyncClient, site: StubWebsite, app: FastAPI
) -> None:
    monitor = await create(client)
    other = await create(client, "https://example.org/")
    first = await start_held_check(client, site, monitor["id"])

    # Time limits: if overlap protection were broken, these would wait for the
    # held fetch forever instead of failing.
    error = await asyncio.wait_for(check(client, monitor["id"], expected=409), timeout=5)
    assert error["code"] == "check_in_progress"
    # A different monitor is not blocked.
    other_task = asyncio.create_task(client.post(f"/api/monitors/{other['id']}/check"))
    await asyncio.sleep(0.05)
    assert site.gate is not None
    site.gate.set()
    assert (await asyncio.wait_for(first, timeout=5)).json()["status"] == "baseline"
    assert (await asyncio.wait_for(other_task, timeout=5)).json()["status"] == "baseline"
    # Released afterwards.
    assert (await check(client, monitor["id"]))["status"] == "unchanged"
    assert await count(app, CheckRun) == 3


async def test_url_edit_during_check_discards_the_old_result(
    client: AsyncClient, site: StubWebsite, app: FastAPI
) -> None:
    monitor = await create(client)
    task = await start_held_check(client, site, monitor["id"])
    response = await client.patch(
        f"/api/monitors/{monitor['id']}", json={"url": "https://example.com/new"}
    )
    assert response.status_code == 200
    assert site.gate is not None
    site.gate.set()
    run = (await task).json()
    assert run["status"] == "failed" and run["error_code"] == "url_changed"
    detail = await get_json(client, f"/api/monitors/{monitor['id']}")
    assert detail["last_status"] == "pending"  # the new URL has not been checked
    assert detail["url_revision"] == 2
    assert await count(app, Observation) == 0


async def test_delete_during_check_saves_nothing(
    client: AsyncClient, site: StubWebsite, app: FastAPI
) -> None:
    monitor = await create(client)
    task = await start_held_check(client, site, monitor["id"])
    assert (await client.delete(f"/api/monitors/{monitor['id']}")).status_code == 204
    assert site.gate is not None
    site.gate.set()
    response = await task
    assert response.status_code == 404
    assert await count(app, CheckRun) == 0
    assert await count(app, Observation) == 0


async def test_pause_during_check_saves_result_but_schedules_nothing(
    client: AsyncClient, site: StubWebsite
) -> None:
    monitor = await create(client)
    task = await start_held_check(client, site, monitor["id"])
    await client.post(f"/api/monitors/{monitor['id']}/pause")
    assert site.gate is not None
    site.gate.set()
    assert (await task).json()["status"] == "baseline"
    detail = await get_json(client, f"/api/monitors/{monitor['id']}")
    assert detail["is_active"] is False
    assert detail["next_check_at"] is None


# --- history endpoints ------------------------------------------------------------


async def test_check_history_is_newest_first_and_paginated(
    client: AsyncClient, site: StubWebsite
) -> None:
    monitor = await create(client)
    await check(client, monitor["id"])
    site.error = FetchError("timeout", "The website took too long to respond")
    await check(client, monitor["id"])
    site.error = None
    await check(client, monitor["id"])

    history = await get_json(client, f"/api/monitors/{monitor['id']}/checks")
    assert history["total"] == 3
    assert [r["status"] for r in history["items"]] == ["unchanged", "failed", "baseline"]
    page_2 = await get_json(client, f"/api/monitors/{monitor['id']}/checks?limit=1&offset=1")
    assert [r["status"] for r in page_2["items"]] == ["failed"]
    assert (page_2["limit"], page_2["offset"], page_2["total"]) == (1, 1, 3)


async def test_observation_list_has_no_text_but_has_length(client: AsyncClient) -> None:
    monitor = await create(client)
    await check(client, monitor["id"])
    items = (await get_json(client, f"/api/monitors/{monitor['id']}/observations"))["items"]
    assert len(items) == 1
    assert "extracted_text" not in items[0]
    assert items[0]["text_length"] == len("Version 1.0\n\nStable release")


@pytest.mark.parametrize("kind", ["checks", "observations", "changes"])
async def test_history_validation_and_unknown_monitor(client: AsyncClient, kind: str) -> None:
    monitor = await create(client)
    assert (await client.get(f"/api/monitors/999/{kind}")).status_code == 404
    for bad in ("limit=0", "limit=201", "offset=-1"):
        response = await client.get(f"/api/monitors/{monitor['id']}/{kind}?{bad}")
        assert response.status_code == 422, bad


async def test_unknown_observation_and_change_are_404(client: AsyncClient) -> None:
    assert (await client.get("/api/observations/1")).status_code == 404
    assert (await client.get("/api/changes/1")).status_code == 404
    assert (await client.get("/api/changes/0")).status_code == 422


# --- restart recovery ---------------------------------------------------------------


async def test_interrupted_runs_are_marked_failed_at_startup(
    tmp_path: Path, site: StubWebsite
) -> None:
    settings = make_settings(tmp_path)
    first = create_app(settings, fetcher=site)
    async with first.router.lifespan_context(first):
        transport = ASGITransport(app=first, raise_app_exceptions=False)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            monitor = await create(client)
        sessionmaker: async_sessionmaker[AsyncSession] = first.state.sessionmaker
        async with sessionmaker() as session:
            # Simulate a crash in the middle of a check.
            session.add(CheckRun(monitor_id=monitor["id"], status=CheckRunStatus.RUNNING))
            await session.commit()

    second = create_app(settings, fetcher=site)
    async with second.router.lifespan_context(second):
        transport = ASGITransport(app=second, raise_app_exceptions=False)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            runs = (await get_json(client, f"/api/monitors/{monitor['id']}/checks"))["items"]
            assert runs[0]["status"] == "failed"
            assert runs[0]["error_code"] == "interrupted"
            assert runs[0]["finished_at"] is not None
            # And the monitor can be checked again.
            assert (await check(client, monitor["id"]))["status"] == "baseline"


async def test_recover_interrupted_runs_leaves_finished_runs_alone(app: FastAPI) -> None:
    sessionmaker: async_sessionmaker[AsyncSession] = app.state.sessionmaker
    async with sessionmaker() as session:
        monitor = Monitor(name="m", url="https://example.com/", check_interval_seconds=3600)
        session.add(monitor)
        await session.flush()
        session.add(CheckRun(monitor_id=monitor.id, status=CheckRunStatus.UNCHANGED))
        session.add(CheckRun(monitor_id=monitor.id, status=CheckRunStatus.RUNNING))
        await session.commit()
    assert await recover_interrupted_runs(sessionmaker) == 1
    async with sessionmaker() as session:
        statuses = sorted((await session.scalars(select(CheckRun.status))).all())
    assert statuses == ["failed", "unchanged"]


def test_runner_is_created_per_app(app: FastAPI) -> None:
    assert isinstance(app.state.check_runner, CheckRunner)


async def test_checks_do_not_change_updated_at(client: AsyncClient) -> None:
    # ``updated_at`` means "the user last edited this monitor", not "last checked".
    monitor = await create(client)
    await check(client, monitor["id"])
    detail = await get_json(client, f"/api/monitors/{monitor['id']}")
    assert detail["updated_at"] == monitor["updated_at"]
    assert detail["last_attempt_at"] != monitor["updated_at"]


async def test_history_lists_do_not_load_large_text(
    app: FastAPI, client: AsyncClient, site: StubWebsite
) -> None:
    monitor = await create(client)
    await check(client, monitor["id"])
    site.body = page("Changed")
    await check(client, monitor["id"])
    sessionmaker: async_sessionmaker[AsyncSession] = app.state.sessionmaker
    async with sessionmaker() as session:
        rows, _ = await history_service.list_observations(
            session, monitor["id"], limit=10, offset=0
        )
        changes, _ = await history_service.list_changes(session, monitor["id"], limit=10, offset=0)
        assert all("extracted_text" in inspect(r.observation).unloaded for r in rows)
        assert all("diff_text" in inspect(c).unloaded for c in changes)


async def test_cancelled_check_is_recorded_as_interrupted_right_away(
    app: FastAPI, client: AsyncClient, site: StubWebsite
) -> None:
    monitor = await create(client)
    before = await get_json(client, f"/api/monitors/{monitor['id']}")
    site.gate = asyncio.Event()  # the website hangs
    runner: CheckRunner = app.state.check_runner
    task = asyncio.create_task(runner.run_check(monitor["id"]))
    await asyncio.wait_for(site.entered.wait(), timeout=5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    runs = (await get_json(client, f"/api/monitors/{monitor['id']}/checks"))["items"]
    assert [(r["status"], r["error_code"]) for r in runs] == [("failed", "interrupted")]
    after = await get_json(client, f"/api/monitors/{monitor['id']}")
    assert after["last_status"] == "pending"  # not a website failure
    assert after["next_check_at"] == before["next_check_at"]  # still due
    assert not runner.is_running(monitor["id"])


async def test_late_interruption_does_not_overwrite_a_saved_result(
    app: FastAPI, client: AsyncClient
) -> None:
    # A cancellation can arrive just after the result was committed (e.g. while
    # the database session closes). Recording "interrupted" must then do nothing.
    monitor = await create(client)
    run = await check(client, monitor["id"])
    runner: CheckRunner = app.state.check_runner
    started = checks_module._Started(
        run["id"], monitor["id"], monitor["url"], 1, FULL_PAGE, 1, ts(run["started_at"]), 1, None
    )
    await runner._record_interrupted(started)

    runs = (await get_json(client, f"/api/monitors/{monitor['id']}/checks"))["items"]
    assert [(r["status"], r["error_code"]) for r in runs] == [("baseline", None)]
    assert runs[0]["observation_id"] == run["observation_id"]
