"""V3 milestone 1: settings versions and the comparison representation.

Every saved version records the settings version (``comparison_configs``) and
the comparison format that produced its compared text; a check only compares
texts with the same ones. Upgrading a V2 database rebuilds each monitor's
settings history without touching any text or hash, so monitors keep
comparing with their last saved version.
"""

import logging
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import ComparisonConfig, Monitor
from app.db.session import create_engine
from app.main import create_app
from app.services.comparison_configs import add_config_version
from app.services.content import process_html
from app.services.fingerprint import content_hash
from app.tests.conftest import make_settings
from app.tests.test_checks import StubWebsite, check, get_json, page
from app.tests.test_extraction_settings import migrate_to

V2_REVISION = "2fed9d6af79e"
ETAG = '"v1"'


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


async def create(client: AsyncClient, **fields: Any) -> dict[str, Any]:
    body = {"name": "Docs", "url": "https://example.com/docs", "check_interval_seconds": 3600}
    response = await client.post("/api/monitors", json={**body, **fields})
    assert response.status_code == 201, response.text
    data: dict[str, Any] = response.json()
    return data


async def patch(client: AsyncClient, monitor_id: int, **fields: Any) -> Any:
    return await client.patch(f"/api/monitors/{monitor_id}", json=fields)


async def versions(app: FastAPI, monitor_id: int) -> list[tuple[int, str, str | None]]:
    sessionmaker: async_sessionmaker[AsyncSession] = app.state.sessionmaker
    async with sessionmaker() as session:
        rows = await session.scalars(
            select(ComparisonConfig)
            .where(ComparisonConfig.monitor_id == monitor_id)
            .order_by(ComparisonConfig.version)
        )
        return [(c.version, str(c.extraction_mode), c.extraction_expression) for c in rows]


async def sql(app: FastAPI, statement: str, **params: Any) -> None:
    sessionmaker: async_sessionmaker[AsyncSession] = app.state.sessionmaker
    async with sessionmaker() as session:
        await session.execute(text(statement), params)
        await session.commit()


async def latest_observation(client: AsyncClient, monitor_id: int) -> dict[str, Any]:
    items = (await get_json(client, f"/api/monitors/{monitor_id}/observations"))["items"]
    data: dict[str, Any] = await get_json(client, f"/api/observations/{items[0]['id']}")
    return data


# --- settings versions -----------------------------------------------------------


async def test_a_new_monitor_starts_with_settings_version_1(
    app: FastAPI, client: AsyncClient
) -> None:
    monitor = await create(client, extraction_mode="html_css_selector", extraction_expression="p")
    assert await versions(app, monitor["id"]) == [(1, "html_css_selector", "p")]
    sessionmaker: async_sessionmaker[AsyncSession] = app.state.sessionmaker
    async with sessionmaker() as session:
        config = await session.scalar(select(ComparisonConfig))
    assert config is not None
    # Nothing ignored, no options: compared exactly as extracted.
    assert (config.ignore_rules, config.normalization) == ([], {})


async def test_only_extraction_edits_add_a_settings_version(
    app: FastAPI, client: AsyncClient
) -> None:
    monitor_id = (await create(client))["id"]
    for edit in (
        {"name": "Renamed"},
        {"url": "https://example.org/other"},
        {"check_interval_seconds": 7200},
        {"extraction_mode": "html_full_page"},  # the same settings again
    ):
        assert (await patch(client, monitor_id, **edit)).status_code == 200
    assert await versions(app, monitor_id) == [(1, "html_full_page", None)]

    await patch(client, monitor_id, extraction_mode="html_css_selector", extraction_expression="p")
    await patch(client, monitor_id, extraction_expression="main")
    await patch(client, monitor_id, extraction_mode="html_full_page")
    # Back to the whole page is a new version, not version 1 again: versions
    # are the settings history, in order.
    assert await versions(app, monitor_id) == [
        (1, "html_full_page", None),
        (2, "html_css_selector", "p"),
        (3, "html_css_selector", "main"),
        (4, "html_full_page", None),
    ]


async def test_a_refused_edit_adds_no_settings_version(app: FastAPI, client: AsyncClient) -> None:
    monitor_id = (await create(client))["id"]
    response = await patch(
        client, monitor_id, extraction_mode="html_xpath", extraction_expression="//p["
    )
    assert response.status_code == 422
    assert await versions(app, monitor_id) == [(1, "html_full_page", None)]


async def test_saved_versions_record_their_settings_version(
    client: AsyncClient, site: StubWebsite
) -> None:
    monitor_id = (await create(client))["id"]
    assert (await check(client, monitor_id))["status"] == "baseline"
    first = await latest_observation(client, monitor_id)
    assert (first["settings_version"], first["comparison_format"]) == (1, "text-1")
    # Nothing was left out, so only the extracted text is stored.
    assert first["comparison_text"] is None
    assert first["content_hash"] == content_hash(first["extracted_text"])

    await patch(client, monitor_id, extraction_mode="html_css_selector", extraction_expression="p")
    assert (await check(client, monitor_id))["status"] == "baseline"
    second = await latest_observation(client, monitor_id)
    assert (second["settings_version"], second["comparison_format"]) == (2, "text-1")
    summaries = (await get_json(client, f"/api/monitors/{monitor_id}/observations"))["items"]
    assert [o["settings_version"] for o in summaries] == [2, 1]


@pytest.mark.parametrize(("mode", "expression"), [("json_full", None), ("json_path", "$.a")])
async def test_json_versions_use_the_json_comparison_format(
    client: AsyncClient, site: StubWebsite, mode: str, expression: str | None
) -> None:
    site.body, site.content_type = b'{"a": 1}', "application/json"
    monitor_id = (await create(client, extraction_mode=mode, extraction_expression=expression))[
        "id"
    ]
    assert (await check(client, monitor_id))["status"] == "baseline"
    observation = await latest_observation(client, monitor_id)
    assert (observation["comparison_format"], observation["comparison_text"]) == ("json-1", None)


async def test_a_change_page_shows_both_settings_versions(
    client: AsyncClient, site: StubWebsite
) -> None:
    monitor_id = (await create(client))["id"]
    await check(client, monitor_id)
    site.body = page("Version 2.0")
    run = await check(client, monitor_id)
    assert run["status"] == "changed"
    changes = (await get_json(client, f"/api/monitors/{monitor_id}/changes"))["items"]
    change = await get_json(client, f"/api/changes/{changes[0]['id']}")
    for side in ("previous_observation", "current_observation"):
        assert change[side]["settings_version"] == 1
        assert change[side]["comparison_text"] is None


# --- what is compared ------------------------------------------------------------


async def test_texts_of_different_settings_versions_are_never_compared(
    app: FastAPI, client: AsyncClient, site: StubWebsite
) -> None:
    monitor_id = (await create(client))["id"]
    await check(client, monitor_id)
    # A new version with the same extraction settings and URL revision (as V3
    # ignore rules will add): the old text was made with other settings.
    sessionmaker: async_sessionmaker[AsyncSession] = app.state.sessionmaker
    async with sessionmaker() as session:
        monitor = await session.get(Monitor, monitor_id)
        assert monitor is not None
        await add_config_version(session, monitor, monitor.created_at)
        await session.commit()

    site.body = page("Version 2.0")  # would be a change within one version
    assert (await check(client, monitor_id))["status"] == "baseline"
    assert (await latest_observation(client, monitor_id))["settings_version"] == 2
    assert (await get_json(client, f"/api/monitors/{monitor_id}/changes"))["total"] == 0


@pytest.mark.parametrize("same_page", [True, False])
async def test_texts_of_another_comparison_format_are_never_compared(
    app: FastAPI, client: AsyncClient, site: StubWebsite, same_page: bool
) -> None:
    monitor_id = (await create(client))["id"]
    await check(client, monitor_id)
    # As if the last text had been made by older comparison rules.
    await sql(app, "UPDATE observations SET comparison_format = 'text-0'")
    if not same_page:
        site.body = page("Version 2.0")
    # Even the same text (same hash) is a new baseline: never "unchanged" or
    # "changed" across formats.
    assert (await check(client, monitor_id))["status"] == "baseline"
    assert (await latest_observation(client, monitor_id))["comparison_format"] == "text-1"


async def test_a_304_does_not_stand_for_a_text_of_another_comparison_format(
    app: FastAPI, client: AsyncClient, site: StubWebsite
) -> None:
    site.etag = ETAG
    monitor_id = (await create(client))["id"]
    await check(client, monitor_id)
    assert (await check(client, monitor_id))["not_modified"] is True  # validators are used

    await sql(app, "UPDATE observations SET comparison_format = 'text-0'")
    run = await check(client, monitor_id)
    assert site.validators[-1] is None  # a full fetch, not a conditional one
    assert (run["status"], run["not_modified"]) == ("baseline", False)


async def test_a_304_does_not_stand_for_a_text_of_another_settings_version(
    app: FastAPI, client: AsyncClient, site: StubWebsite
) -> None:
    site.etag = ETAG
    monitor_id = (await create(client))["id"]
    await check(client, monitor_id)
    sessionmaker: async_sessionmaker[AsyncSession] = app.state.sessionmaker
    async with sessionmaker() as session:
        monitor = await session.get(Monitor, monitor_id)
        assert monitor is not None
        await add_config_version(session, monitor, monitor.created_at)
        await session.commit()

    run = await check(client, monitor_id)
    assert site.validators[-1] is None
    assert (run["status"], run["not_modified"]) == ("baseline", False)


async def test_the_compared_text_is_what_is_hashed_and_diffed(
    app: FastAPI, client: AsyncClient, site: StubWebsite
) -> None:
    monitor_id = (await create(client))["id"]
    await check(client, monitor_id)
    # As if rules had left only this text of the last version for comparison.
    await sql(
        app,
        "UPDATE observations SET comparison_text = :t, content_hash = :h",
        t="Only this was compared",
        h=content_hash("Only this was compared"),
    )
    # The page itself did not change, but what is compared now did.
    run = await check(client, monitor_id)
    assert run["status"] == "changed"
    changes = (await get_json(client, f"/api/monitors/{monitor_id}/changes"))["items"]
    change = await get_json(client, f"/api/changes/{changes[0]['id']}")
    assert "-Only this was compared" in change["diff_text"].splitlines()
    assert change["previous_observation"]["comparison_text"] == "Only this was compared"
    # The new version compared its extracted text as it is.
    assert change["current_observation"]["comparison_text"] is None


async def test_settings_out_of_step_with_the_monitor_get_a_new_version(
    app: FastAPI, client: AsyncClient, site: StubWebsite, caplog: pytest.LogCaptureFixture
) -> None:
    # Only a bug or a hand-edited database can do this; a check must then not
    # compare with the wrong settings.
    monitor_id = (await create(client))["id"]
    await check(client, monitor_id)
    await sql(
        app,
        "UPDATE monitors SET extraction_mode = 'html_css_selector', extraction_expression = 'p'",
    )
    with caplog.at_level(logging.WARNING):
        assert (await check(client, monitor_id))["status"] == "baseline"
    assert "does not match" in caplog.text
    assert await versions(app, monitor_id) == [
        (1, "html_full_page", None),
        (2, "html_css_selector", "p"),
    ]
    assert (await latest_observation(client, monitor_id))["settings_version"] == 2


async def test_a_monitor_without_any_settings_version_gets_one(
    app: FastAPI, client: AsyncClient
) -> None:
    monitor_id = (await create(client))["id"]
    await sql(app, "DELETE FROM comparison_configs")
    assert (await check(client, monitor_id))["status"] == "baseline"
    assert await versions(app, monitor_id) == [(1, "html_full_page", None)]


# --- upgrade of a V2 database ------------------------------------------------------

T0 = "2026-12-20 08:00:00.000000"
EDITED = "2026-12-27 09:30:00.000000"


def _time(day: int) -> str:
    return f"2026-12-{day:02d} 10:00:00.000000"


PAGES = {
    1: page("Version 1.0"),
    2: page("Version 1.1"),
    3: page("Release notes"),
    4: page("Version 2.0"),
    5: page("Version 2.1"),
    6: page("Kept as it is"),
}


async def make_v2_database(path: Path) -> list[tuple[Any, ...]]:
    """A database as V2 left it. Returns its observation rows."""
    engine = create_engine(path)
    await migrate_to(engine, V2_REVISION)
    monitors = [
        # id, url_revision, mode, expression, updated_at
        # 1: whole page -> CSS -> whole page, all checked.
        (1, 3, "html_full_page", None, _time(24)),
        # 2: checked with the whole page, then edited to CSS but not checked yet.
        (2, 2, "html_css_selector", "h1", EDITED),
        # 3: never checked.
        (3, 1, "json_path", "$.a", T0),
        # 4: JSON.
        (4, 1, "json_full", None, T0),
    ]
    observations = [
        # id, monitor, url_revision, mode, expression, day, text
        (1, 1, 1, "html_full_page", None, 21, PAGES[1]),
        (2, 1, 1, "html_full_page", None, 22, PAGES[2]),
        (3, 1, 2, "html_css_selector", "p", 23, PAGES[3]),
        (4, 1, 3, "html_full_page", None, 24, PAGES[4]),
        (5, 1, 3, "html_full_page", None, 25, PAGES[5]),
        (6, 2, 1, "html_full_page", None, 21, PAGES[6]),
        (7, 4, 1, "json_full", None, 21, None),
    ]
    async with engine.begin() as conn:
        for monitor_id, revision, mode, expression, updated in monitors:
            await conn.execute(
                text(
                    "INSERT INTO monitors (id, name, url, url_revision, extraction_mode,"
                    " extraction_expression, check_interval_seconds, is_active, created_at,"
                    " updated_at, next_check_at, last_status) VALUES (:id, 'M', :url, :rev,"
                    " :mode, :expr, 3600, 1, :t0, :updated, :t0, 'unchanged')"
                ),
                {
                    "id": monitor_id,
                    "url": f"https://example.com/{monitor_id}",
                    "rev": revision,
                    "mode": mode,
                    "expr": expression,
                    "t0": T0,
                    "updated": updated,
                },
            )
        for obs_id, monitor_id, revision, mode, expression, day, body in observations:
            if body is None:
                extracted, version = '{\n  "a": 1\n}', "json-1"
            else:
                extracted, version = process_html(body, "utf-8", max_chars=500_000).text, "1"
            await conn.execute(
                text(
                    "INSERT INTO observations (id, monitor_id, url_revision, fetched_at,"
                    " requested_url, final_url, http_status_code, content_type, extracted_text,"
                    " text_truncated, content_hash, response_bytes, extractor_version,"
                    " extraction_mode, extraction_expression, match_count) VALUES (:id,"
                    " :monitor, :rev, :t, 'https://example.com/', 'https://example.com/', 200,"
                    " 'text/html', :text, 0, :hash, 100, :version, :mode, :expr, NULL)"
                ),
                {
                    "id": obs_id,
                    "monitor": monitor_id,
                    "rev": revision,
                    "t": _time(day),
                    "text": extracted,
                    "hash": content_hash(extracted),
                    "version": version,
                    "mode": mode,
                    "expr": expression,
                },
            )
        await conn.execute(
            text(
                "INSERT INTO change_events (monitor_id, previous_observation_id,"
                " current_observation_id, created_at, diff_text, diff_truncated, added_lines,"
                " removed_lines) VALUES (1, 4, 5, :t, '--- previous', 0, 1, 1)"
            ),
            {"t": _time(25)},
        )
        rows = (await conn.execute(text(OBSERVATION_COLUMNS))).all()
    await engine.dispose()
    return [tuple(row) for row in rows]


# Every V2 column of every observation: none may change in the upgrade.
OBSERVATION_COLUMNS = (
    "SELECT id, monitor_id, url_revision, fetched_at, requested_url, final_url,"
    " http_status_code, content_type, extracted_text, text_truncated, content_hash,"
    " response_bytes, extractor_version, extraction_mode, extraction_expression, match_count"
    " FROM observations ORDER BY id"
)


async def test_v2_database_upgrade_rebuilds_the_settings_history(
    tmp_path: Path, site: StubWebsite
) -> None:
    before = await make_v2_database(tmp_path / "test.db")

    application = create_app(make_settings(tmp_path), fetcher=site)
    async with application.router.lifespan_context(application):
        sessionmaker: async_sessionmaker[AsyncSession] = application.state.sessionmaker
        async with sessionmaker() as session:
            after = [tuple(row) for row in (await session.execute(text(OBSERVATION_COLUMNS)))]
            configs = (
                await session.execute(
                    text(
                        "SELECT monitor_id, version, extraction_mode, extraction_expression,"
                        " ignore_rules, normalization, created_at FROM comparison_configs"
                        " ORDER BY monitor_id, version"
                    )
                )
            ).all()
            links = (
                await session.execute(
                    text(
                        "SELECT o.id, c.version, o.comparison_format, o.comparison_text"
                        " FROM observations o JOIN comparison_configs c ON c.id = o.config_id"
                        " AND c.monitor_id = o.monitor_id ORDER BY o.id"
                    )
                )
            ).all()
        # No text, hash or other V2 value was rewritten.
        assert after == before
        assert [tuple(c) for c in configs] == [
            (1, 1, "html_full_page", None, "[]", "{}", T0),
            (1, 2, "html_css_selector", "p", "[]", "{}", _time(23)),
            (1, 3, "html_full_page", None, "[]", "{}", _time(24)),
            (2, 1, "html_full_page", None, "[]", "{}", T0),
            (2, 2, "html_css_selector", "h1", "[]", "{}", EDITED),  # the unchecked edit
            (3, 1, "json_path", "$.a", "[]", "{}", T0),
            (4, 1, "json_full", None, "[]", "{}", T0),
        ]
        assert [tuple(link) for link in links] == [
            (1, 1, "text-1", None),
            (2, 1, "text-1", None),
            (3, 2, "text-1", None),
            (4, 3, "text-1", None),
            (5, 3, "text-1", None),
            (6, 1, "text-1", None),
            (7, 1, "json-1", None),
        ]

        transport = ASGITransport(app=application, raise_app_exceptions=False)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # Still comparing with the last V2 version: no new baseline...
            site.body = PAGES[5]
            run = await check(client, 1)
            assert (run["status"], run["observation_id"]) == ("unchanged", 5)
            # ...and a real change is found against the V2 text.
            site.body = page("Version 2.2")
            assert (await check(client, 1))["status"] == "changed"
            assert (await latest_observation(client, 1))["settings_version"] == 3
            # The unchecked edit starts its baseline with its own version.
            site.body = b"<html><body><h1>Kept as it is</h1></body></html>"
            assert (await check(client, 2))["status"] == "baseline"
            assert (await latest_observation(client, 2))["settings_version"] == 2
            # New edits continue the numbering.
            await patch(client, 1, extraction_mode="html_css_selector", extraction_expression="p")
            assert (await versions(application, 1))[-1] == (4, "html_css_selector", "p")


async def test_v2_database_upgrade_keeps_json_monitors_comparing(
    tmp_path: Path, site: StubWebsite
) -> None:
    await make_v2_database(tmp_path / "test.db")
    application = create_app(make_settings(tmp_path), fetcher=site)
    async with application.router.lifespan_context(application):
        transport = ASGITransport(app=application, raise_app_exceptions=False)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            site.body, site.content_type = b'{ "a" : 1 }', "application/json"
            run = await check(client, 4)
            assert (run["status"], run["observation_id"]) == ("unchanged", 7)
