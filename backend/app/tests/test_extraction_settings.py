"""V2 extraction settings: storage, validation, new baselines, upgrade from V1.

Only the whole page can be monitored so far; the other modes are refused until
their milestone adds them to ``extraction_config.AVAILABLE_MODES``. Tests that
need a second mode make one available with ``monkeypatch`` (the extraction
itself is not involved in those tests).
"""

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.db import migrate
from app.db.models import ChangeEvent, ExtractionMode, Monitor, Observation
from app.db.session import create_engine
from app.main import create_app
from app.services.content import process_content, process_html
from app.services.extraction_config import FULL_PAGE, ExtractionConfig
from app.tests.conftest import make_settings
from app.tests.test_checks import (
    StubWebsite,
    check,
    count,
    get_json,
    page,
    start_held_check,
)

CSS = ExtractionMode.HTML_CSS_SELECTOR
NOT_YET_AVAILABLE = [m for m in ExtractionMode if m != ExtractionMode.HTML_FULL_PAGE]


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


@pytest.fixture
def css_available(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pretend CSS selectors are implemented (as they will be in V2-2)."""
    monkeypatch.setattr(
        "app.services.extraction_config.AVAILABLE_MODES",
        frozenset({ExtractionMode.HTML_FULL_PAGE, CSS}),
    )


async def post_monitor(client: AsyncClient, **fields: Any) -> Any:
    body = {"name": "Docs", "url": "https://example.com/docs", "check_interval_seconds": 3600}
    return await client.post("/api/monitors", json={**body, **fields})


async def patch(client: AsyncClient, monitor_id: int, **fields: Any) -> Any:
    return await client.patch(f"/api/monitors/{monitor_id}", json=fields)


# --- defaults and validation ------------------------------------------------------


async def test_new_monitor_defaults_to_the_whole_page(client: AsyncClient) -> None:
    response = await post_monitor(client)
    assert response.status_code == 201
    monitor = response.json()
    assert monitor["extraction_mode"] == "html_full_page"
    assert monitor["extraction_expression"] is None


async def test_whole_page_can_be_chosen_explicitly(client: AsyncClient) -> None:
    response = await post_monitor(client, extraction_mode="html_full_page")
    assert response.status_code == 201
    assert response.json()["extraction_mode"] == "html_full_page"


@pytest.mark.parametrize("mode", NOT_YET_AVAILABLE)
async def test_modes_not_implemented_yet_are_refused(
    client: AsyncClient, app: FastAPI, mode: ExtractionMode
) -> None:
    response = await post_monitor(client, extraction_mode=mode.value, extraction_expression="x")
    assert response.status_code == 422
    assert response.json()["code"] == "extraction_mode_unavailable"
    assert "not available yet" in response.json()["detail"]
    assert await count(app, Monitor) == 0


async def test_unknown_mode_is_refused(client: AsyncClient) -> None:
    response = await post_monitor(client, extraction_mode="regex")
    assert response.status_code == 422


async def test_whole_page_takes_no_expression(client: AsyncClient) -> None:
    response = await post_monitor(client, extraction_expression="main")
    assert response.status_code == 422
    assert "does not use an expression" in response.json()["detail"]


async def test_expression_mode_needs_an_expression(
    client: AsyncClient, css_available: None
) -> None:
    response = await post_monitor(client, extraction_mode=CSS.value)
    assert response.status_code == 422
    assert "needs an expression" in response.json()["detail"]
    created = await post_monitor(client, extraction_mode=CSS.value, extraction_expression=" main ")
    assert created.status_code == 201
    assert created.json()["extraction_expression"] == "main"  # trimmed


@pytest.mark.parametrize(
    ("expression", "reason"),
    [
        ("", "empty"),
        ("   ", "only spaces (empty after trimming)"),
        ("x" * 1001, "longer than 1000 characters"),
        ("main\narticle", "newline"),
        ("main\tarticle", "tab"),
    ],
)
async def test_bad_expressions_are_refused(
    client: AsyncClient, css_available: None, expression: str, reason: str
) -> None:
    response = await post_monitor(
        client, extraction_mode=CSS.value, extraction_expression=expression
    )
    assert response.status_code == 422, reason


async def test_explicit_null_is_refused_on_edit(client: AsyncClient) -> None:
    monitor = (await post_monitor(client)).json()
    response = await patch(client, monitor["id"], extraction_mode=None)
    assert response.status_code == 422


# --- edits and new baselines ------------------------------------------------------


async def test_unchanged_settings_do_not_start_a_new_baseline(client: AsyncClient) -> None:
    monitor = (await post_monitor(client)).json()
    await check(client, monitor["id"])
    response = await patch(client, monitor["id"], extraction_mode="html_full_page")
    assert response.status_code == 200
    after = response.json()
    assert after["url_revision"] == 1
    assert after["last_status"] == "unchanged"


async def test_refused_edit_changes_nothing(client: AsyncClient) -> None:
    monitor = (await post_monitor(client)).json()
    await check(client, monitor["id"])
    for fields in (
        {"name": "Renamed", "extraction_expression": "main"},  # whole page: no expression
        {"name": "Renamed", "extraction_mode": CSS.value, "extraction_expression": "main"},
    ):
        response = await patch(client, monitor["id"], **fields)
        assert response.status_code == 422
    after = await get_json(client, f"/api/monitors/{monitor['id']}")
    assert after["name"] == "Docs"
    assert after["url_revision"] == 1
    assert after["extraction_mode"] == "html_full_page"


async def test_settings_changes_start_new_baselines(
    client: AsyncClient, site: StubWebsite, app: FastAPI, css_available: None
) -> None:
    monitor = (await post_monitor(client)).json()
    mid = monitor["id"]
    await check(client, mid)

    # Switching to a mode with an expression needs the expression.
    response = await patch(client, mid, extraction_mode=CSS.value)
    assert response.status_code == 422

    steps: list[tuple[dict[str, Any], str | None]] = [
        ({"extraction_mode": CSS.value, "extraction_expression": "main"}, "main"),
        ({"extraction_expression": "article"}, "article"),  # same mode, new expression
        ({"extraction_mode": "html_full_page"}, None),  # back: expression cleared
    ]
    for revision, (fields, expression) in enumerate(steps, start=2):
        response = await patch(client, mid, **fields)
        assert response.status_code == 200, response.text
        after = response.json()
        assert after["url_revision"] == revision
        assert after["extraction_expression"] == expression
        assert after["last_status"] == "pending"
        assert after["last_success_at"] is None
        assert after["next_check_at"] is not None  # due now

    # Sending the current expression again is not a change.
    await patch(client, mid, extraction_mode=CSS.value, extraction_expression="main")
    response = await patch(client, mid, extraction_expression="main")
    assert response.json()["url_revision"] == 5
    assert await count(app, ChangeEvent) == 0  # a settings change is never a "change"


async def test_switching_between_expression_modes_needs_a_new_expression(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A CSS selector is not an XPath: switching modes must never silently
    # reuse the old expression with the new mode.
    monkeypatch.setattr(
        "app.services.extraction_config.AVAILABLE_MODES",
        frozenset({ExtractionMode.HTML_FULL_PAGE, CSS, ExtractionMode.HTML_XPATH}),
    )
    monitor = (
        await post_monitor(client, extraction_mode=CSS.value, extraction_expression="main")
    ).json()
    response = await patch(client, monitor["id"], extraction_mode="html_xpath")
    assert response.status_code == 422
    assert "needs an expression" in response.json()["detail"]
    after = await get_json(client, f"/api/monitors/{monitor['id']}")
    assert (after["extraction_mode"], after["extraction_expression"]) == (CSS.value, "main")
    response = await patch(
        client, monitor["id"], extraction_mode="html_xpath", extraction_expression="//main"
    )
    assert response.status_code == 200
    assert response.json()["extraction_expression"] == "//main"


async def test_settings_edit_during_check_discards_the_old_result(
    client: AsyncClient, site: StubWebsite, app: FastAPI, css_available: None
) -> None:
    monitor = (await post_monitor(client)).json()
    task = await start_held_check(client, site, monitor["id"])
    response = await patch(
        client, monitor["id"], extraction_mode=CSS.value, extraction_expression="main"
    )
    assert response.status_code == 200
    assert site.gate is not None
    site.gate.set()
    run = (await asyncio.wait_for(task, timeout=5)).json()
    assert run["status"] == "failed" and run["error_code"] == "url_changed"
    assert "extraction settings" in run["error_message"]
    assert await count(app, Observation) == 0


# --- observations record their settings ------------------------------------------


async def test_observations_record_the_settings_that_made_them(client: AsyncClient) -> None:
    monitor = (await post_monitor(client)).json()
    run = await check(client, monitor["id"])
    observation = await get_json(client, f"/api/observations/{run['observation_id']}")
    assert observation["extraction_mode"] == "html_full_page"
    assert observation["extraction_expression"] is None
    assert observation["match_count"] is None
    listed = await get_json(client, f"/api/monitors/{monitor['id']}/observations")
    assert listed["items"][0]["extraction_mode"] == "html_full_page"


async def test_observation_snapshot_follows_the_monitors_settings(
    client: AsyncClient, css_available: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Stand-in for the CSS extraction that V2-2 adds: whatever it returns must
    # be saved together with the settings that produced it.
    seen: list[ExtractionConfig] = []

    def fake_extraction(
        body: bytes, charset: str | None, config: ExtractionConfig, *, max_chars: int
    ) -> Any:
        seen.append(config)
        content = process_html(body, charset, max_chars=max_chars)
        return type(content)(**{**content.__dict__, "match_count": 3})

    monkeypatch.setattr("app.services.checks.process_content", fake_extraction)
    monitor = (
        await post_monitor(client, extraction_mode=CSS.value, extraction_expression="main")
    ).json()
    run = await check(client, monitor["id"])
    assert seen == [ExtractionConfig(CSS, "main")]
    observation = await get_json(client, f"/api/observations/{run['observation_id']}")
    assert observation["extraction_mode"] == CSS.value
    assert observation["extraction_expression"] == "main"
    assert observation["match_count"] == 3


async def test_text_made_with_other_settings_is_never_compared(
    client: AsyncClient, app: FastAPI
) -> None:
    # Second line of defence: even with the same url_revision, an observation
    # made with different settings is not compared (a new baseline is taken).
    monitor = (await post_monitor(client)).json()
    await check(client, monitor["id"])
    sessionmaker: async_sessionmaker[AsyncSession] = app.state.sessionmaker
    async with sessionmaker() as session:
        await session.execute(
            text(
                "UPDATE observations SET extraction_mode = 'html_css_selector', "
                "extraction_expression = 'main'"
            )
        )
        await session.commit()
    assert (await check(client, monitor["id"]))["status"] == "baseline"
    assert await count(app, ChangeEvent) == 0


# --- no silent fallback to the whole page -------------------------------------------


@pytest.mark.parametrize("mode", NOT_YET_AVAILABLE)
def test_unimplemented_modes_are_errors_not_the_whole_page(mode: ExtractionMode) -> None:
    config = ExtractionConfig(mode, None if mode == ExtractionMode.JSON_FULL else "main")
    with pytest.raises(ValueError, match="not implemented"):
        process_content(page("Hello"), "utf-8", config, max_chars=1000)


def test_whole_page_mode_is_exactly_v1_processing() -> None:
    body = page("Version 1.0", "Stable release")
    assert process_content(body, "utf-8", FULL_PAGE, max_chars=1000) == process_html(
        body, "utf-8", max_chars=1000
    )


async def test_check_of_a_mode_this_version_cannot_process_fails_safely(
    client: AsyncClient, app: FastAPI
) -> None:
    # E.g. a database restored from a newer ChangeJo: the check fails, and
    # nothing is saved as if the whole page had been monitored.
    monitor = (await post_monitor(client)).json()
    sessionmaker: async_sessionmaker[AsyncSession] = app.state.sessionmaker
    async with sessionmaker() as session:
        await session.execute(
            text(
                "UPDATE monitors SET extraction_mode = 'html_xpath', "
                "extraction_expression = '//main'"
            )
        )
        await session.commit()
    run = await check(client, monitor["id"])
    assert run["status"] == "failed" and run["error_code"] == "internal_error"
    assert await count(app, Observation) == 0


# --- the database enforces consistent settings -----------------------------------


@pytest.mark.parametrize("table", ["monitors", "observations"])
@pytest.mark.parametrize(
    ("mode", "expression"),
    [
        ("regex", None),  # unknown mode
        ("html_full_page", "main"),  # whole page with an expression
        ("html_css_selector", None),  # selector mode without an expression
        ("json_full", "$.x"),
        ("json_path", None),
    ],
)
async def test_database_refuses_inconsistent_settings(
    client: AsyncClient, app: FastAPI, table: str, mode: str, expression: str | None
) -> None:
    monitor = (await post_monitor(client)).json()
    await check(client, monitor["id"])
    sessionmaker: async_sessionmaker[AsyncSession] = app.state.sessionmaker
    async with sessionmaker() as session:
        with pytest.raises(IntegrityError):
            await session.execute(
                # The table name comes from the fixed parametrize list above.
                text(f"UPDATE {table} SET extraction_mode = :m, extraction_expression = :e"),  # noqa: S608
                {"m": mode, "e": expression},
            )


# --- upgrade of a V1 database -------------------------------------------------------

V1_REVISION = "3850e5ca951b"
V1_TIME = "2026-12-01 10:00:00.000000"


async def migrate_to(engine: AsyncEngine, revision: str) -> None:
    async with engine.connect() as connection:
        await connection.run_sync(
            lambda sync: command.upgrade(migrate._alembic_config(sync), revision)
        )
        await connection.commit()


async def make_v1_database(path: Path, texts: tuple[str, str]) -> None:
    """A database exactly as V1 left it: one monitor, two versions, one change."""
    engine = create_engine(path)
    await migrate_to(engine, V1_REVISION)
    hashes = [process_html(t.encode(), "utf-8", max_chars=500_000) for t in texts]
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO monitors (id, name, url, url_revision, check_interval_seconds,"
                " is_active, created_at, updated_at, next_check_at, last_attempt_at,"
                " last_success_at, last_status, last_error) VALUES (1, 'Docs',"
                " 'https://example.com/docs', 1, 3600, 1, :t, :t, :t, :t, :t, 'changed', NULL)"
            ),
            {"t": V1_TIME},
        )
        for obs_id, content in enumerate(hashes, start=1):
            await conn.execute(
                text(
                    "INSERT INTO observations (id, monitor_id, url_revision, fetched_at,"
                    " requested_url, final_url, http_status_code, content_type,"
                    " extracted_text, content_hash, response_bytes, extractor_version)"
                    " VALUES (:id, 1, 1, :t, 'https://example.com/docs',"
                    " 'https://example.com/docs', 200, 'text/html', :text, :hash, 100, '1')"
                ),
                {"id": obs_id, "t": V1_TIME, "text": content.text, "hash": content.content_hash},
            )
            await conn.execute(
                text(
                    "INSERT INTO check_runs (monitor_id, started_at, finished_at, status,"
                    " http_status_code, duration_ms, observation_id)"
                    " VALUES (1, :t, :t, :status, 200, 50, :id)"
                ),
                {"t": V1_TIME, "status": "baseline" if obs_id == 1 else "changed", "id": obs_id},
            )
        await conn.execute(
            text(
                "INSERT INTO change_events (id, monitor_id, previous_observation_id,"
                " current_observation_id, created_at, diff_text, diff_truncated,"
                " added_lines, removed_lines) VALUES (1, 1, 1, 2, :t, '--- previous', 0, 1, 1)"
            ),
            {"t": V1_TIME},
        )
    await engine.dispose()


async def test_v1_database_upgrades_without_losing_anything(
    tmp_path: Path, site: StubWebsite
) -> None:
    old_page, new_page = page("Version 1.0"), page("Version 1.1")
    await make_v1_database(tmp_path / "test.db", (old_page.decode(), new_page.decode()))

    # Starting the app runs the migration, exactly like an upgraded deployment.
    application = create_app(make_settings(tmp_path), fetcher=site)
    async with application.router.lifespan_context(application):
        transport = ASGITransport(app=application, raise_app_exceptions=False)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            monitor = await get_json(client, "/api/monitors/1")
            assert monitor["extraction_mode"] == "html_full_page"
            assert monitor["extraction_expression"] is None
            assert monitor["url_revision"] == 1
            assert monitor["last_status"] == "changed"
            observations = (await get_json(client, "/api/monitors/1/observations"))["items"]
            assert [o["extraction_mode"] for o in observations] == ["html_full_page"] * 2
            assert [o["match_count"] for o in observations] == [None, None]
            change = await get_json(client, "/api/changes/1")
            assert change["previous_observation_id"] == 1
            assert (await get_json(client, "/api/monitors/1/checks"))["total"] == 2

            # The page hasn't changed since V1's last check: still "unchanged",
            # not a new baseline (V1 history stays comparable).
            site.body = new_page
            run = await check(client, 1)
            assert run["status"] == "unchanged"
            assert run["observation_id"] == 2
            # And a real change is still detected against the V1 text.
            site.body = page("Version 1.2")
            assert (await check(client, 1))["status"] == "changed"
            assert await count(application, ChangeEvent) == 2


async def test_upgrade_keeps_the_v1_constraints_working(tmp_path: Path) -> None:
    # The migration rebuilds both tables (SQLite "batch" mode); the old rules
    # must survive that, e.g. the valid-status check on monitors.
    await make_v1_database(tmp_path / "test.db", ("<p>a</p>", "<p>b</p>"))
    engine = create_engine(tmp_path / "test.db")
    await migrate.run_migrations(engine)
    async with engine.connect() as conn:
        with pytest.raises(IntegrityError):
            await conn.execute(text("UPDATE monitors SET last_status = 'bogus'"))
        await conn.rollback()
        with pytest.raises(IntegrityError):
            await conn.execute(text("UPDATE observations SET monitor_id = 999"))
        await conn.rollback()
    await engine.dispose()
