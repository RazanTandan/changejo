"""V3 milestone 5: settings history and why a check started a new baseline.

Every check that saved or confirmed a text names the settings version of that
text; a baseline also says why nothing was compared: the first check, a new
URL, new settings, or new text rules (an update of ChangeJo). The settings
versions of a monitor are listed newest first, with what each contained.
"""

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.main import create_app
from app.services.safe_fetcher import FetchError
from app.tests.conftest import make_settings
from app.tests.test_checks import StubWebsite, check, get_json, page
from app.tests.test_comparison_settings import sql
from app.tests.test_extraction_settings import make_v1_database

DATE_RULE = {"kind": "css", "expression": ".date"}


@pytest.fixture
def site() -> StubWebsite:
    website = StubWebsite()
    website.body = page("Version 1.0", "Stable release")
    return website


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


async def edit(client: AsyncClient, monitor_id: int, **fields: Any) -> None:
    response = await client.patch(f"/api/monitors/{monitor_id}", json=fields)
    assert response.status_code == 200, response.text


async def runs(client: AsyncClient, monitor_id: int) -> list[tuple[str, int | None, str | None]]:
    """Oldest first: (status, settings version, baseline reason)."""
    items = (await get_json(client, f"/api/monitors/{monitor_id}/checks"))["items"]
    return [(r["status"], r["settings_version"], r["baseline_reason"]) for r in reversed(items)]


async def test_each_check_names_its_settings_version_and_baseline_reason(
    client: AsyncClient, site: StubWebsite
) -> None:
    monitor = await create(client)
    first = await check(client, monitor["id"])
    assert (first["status"], first["settings_version"], first["baseline_reason"]) == (
        "baseline",
        1,
        "first_check",
    )
    await check(client, monitor["id"])
    site.body = page("Version 1.1", "Stable release")
    await check(client, monitor["id"])
    site.error = FetchError("http_error", "The website returned HTTP 404", http_status=404)
    await check(client, monitor["id"])
    assert await runs(client, monitor["id"]) == [
        ("baseline", 1, "first_check"),
        ("unchanged", 1, None),
        ("changed", 1, None),
        ("failed", None, None),  # no text: no settings version either
    ]


async def test_new_settings_are_the_reason_for_the_next_baseline(
    client: AsyncClient, site: StubWebsite
) -> None:
    monitor = await create(client)
    await check(client, monitor["id"])
    await edit(client, monitor["id"], ignore_rules=[DATE_RULE])
    second = await check(client, monitor["id"])
    assert (second["status"], second["settings_version"], second["baseline_reason"]) == (
        "baseline",
        2,
        "new_settings",
    )
    await edit(
        client, monitor["id"], extraction_mode="html_css_selector", extraction_expression="p"
    )
    await check(client, monitor["id"])
    await edit(client, monitor["id"], ignore_case=True)
    await check(client, monitor["id"])
    assert await runs(client, monitor["id"]) == [
        ("baseline", 1, "first_check"),
        ("baseline", 2, "new_settings"),
        ("baseline", 3, "new_settings"),
        ("baseline", 4, "new_settings"),
    ]


async def test_a_new_url_is_the_reason_and_keeps_the_settings_version(
    client: AsyncClient, site: StubWebsite
) -> None:
    monitor = await create(client)
    await check(client, monitor["id"])
    await edit(client, monitor["id"], url="https://example.com/other")
    await check(client, monitor["id"])
    # Changed to another URL and back before any check: still a new start.
    await edit(client, monitor["id"], url="https://example.com/third")
    await edit(client, monitor["id"], url="https://example.com/other")
    await check(client, monitor["id"])
    assert await runs(client, monitor["id"]) == [
        ("baseline", 1, "first_check"),
        ("baseline", 1, "new_url"),
        ("baseline", 1, "new_url"),
    ]


async def test_new_text_rules_are_the_reason_after_an_update(
    app: FastAPI, client: AsyncClient
) -> None:
    monitor = await create(client)
    await check(client, monitor["id"])
    # As if the saved text had been made by an older version of ChangeJo.
    await sql(app, "UPDATE observations SET extractor_version = 'old'")
    await check(client, monitor["id"])
    await sql(app, "UPDATE observations SET comparison_format = 'json-1'")
    await check(client, monitor["id"])
    assert await runs(client, monitor["id"]) == [
        ("baseline", 1, "first_check"),
        ("baseline", 1, "new_text_rules"),
        ("baseline", 1, "new_text_rules"),
    ]


async def test_a_url_change_wins_over_a_settings_change(
    client: AsyncClient, site: StubWebsite
) -> None:
    monitor = await create(client)
    await check(client, monitor["id"])
    await edit(client, monitor["id"], url="https://example.com/other", ignore_rules=[DATE_RULE])
    await check(client, monitor["id"])
    assert (await runs(client, monitor["id"]))[-1] == ("baseline", 2, "new_url")


async def test_settings_versions_are_listed_newest_first(
    client: AsyncClient, site: StubWebsite
) -> None:
    monitor = await create(client)
    await check(client, monitor["id"])
    await check(client, monitor["id"])  # unchanged: no new saved text
    site.body = page("Version 1.1", "Stable release")
    await check(client, monitor["id"])
    await edit(client, monitor["id"], ignore_rules=[DATE_RULE], ignore_case=True)
    await edit(client, monitor["id"], name="Renamed", check_interval_seconds=7200)  # no version
    path = f"/api/monitors/{monitor['id']}/settings-versions"
    listed = await get_json(client, path)
    assert (listed["total"], listed["limit"], listed["offset"]) == (2, 50, 0)
    newest, oldest = listed["items"]
    assert {k: v for k, v in newest.items() if k != "created_at"} == {
        "version": 2,
        "extraction_mode": "html_full_page",
        "extraction_expression": None,
        "ignore_rules": [DATE_RULE],
        "ignore_case": True,
        "saved_versions": 0,
    }
    assert {k: v for k, v in oldest.items() if k != "created_at"} == {
        "version": 1,
        "extraction_mode": "html_full_page",
        "extraction_expression": None,
        "ignore_rules": [],
        "ignore_case": False,
        "saved_versions": 2,
    }
    assert newest["created_at"] >= oldest["created_at"]
    second_page = await get_json(client, f"{path}?limit=1&offset=1")
    assert [v["version"] for v in second_page["items"]] == [1]
    assert second_page["total"] == 2


async def test_settings_versions_of_an_unknown_monitor_are_404(client: AsyncClient) -> None:
    response = await client.get("/api/monitors/999/settings-versions")
    assert (response.status_code, response.json()["code"]) == (404, "not_found")
    for query in ("limit=0", "limit=201", "offset=-1"):
        response = await client.get(f"/api/monitors/1/settings-versions?{query}")
        assert response.status_code == 422


async def test_an_upgraded_v1_history_has_versions_and_reasons(
    tmp_path: Path, site: StubWebsite
) -> None:
    old_page, new_page = page("Version 1.0"), page("Version 1.1")
    await make_v1_database(tmp_path / "test.db", (old_page.decode(), new_page.decode()))
    application = create_app(make_settings(tmp_path), fetcher=site)
    transport = ASGITransport(app=application, raise_app_exceptions=False)
    async with (
        application.router.lifespan_context(application),
        AsyncClient(transport=transport, base_url="http://test") as client,
    ):
        assert await runs(client, 1) == [
            ("baseline", 1, "first_check"),
            ("changed", 1, None),
        ]
        listed = await get_json(client, "/api/monitors/1/settings-versions")
        assert [(v["version"], v["saved_versions"]) for v in listed["items"]] == [(1, 2)]


async def test_other_monitors_never_count(client: AsyncClient, site: StubWebsite) -> None:
    first = await create(client)
    await check(client, first["id"])
    await edit(client, first["id"], ignore_rules=[DATE_RULE])
    second = await create(client, url="https://example.com/second")
    await check(client, second["id"])
    assert await runs(client, second["id"]) == [("baseline", 1, "first_check")]
    listed = await get_json(client, f"/api/monitors/{second['id']}/settings-versions")
    assert [(v["version"], v["saved_versions"]) for v in listed["items"]] == [(1, 1)]
    assert listed["total"] == 1
    listed = await get_json(client, f"/api/monitors/{first['id']}/settings-versions")
    assert [(v["version"], v["saved_versions"]) for v in listed["items"]] == [(2, 0), (1, 1)]


async def test_reasons_hold_when_saved_versions_share_a_time(
    app: FastAPI, client: AsyncClient
) -> None:
    # V1 databases can have several saved versions with the same time: the
    # order of saving (the ID) decides which one came before.
    monitor = await create(client)
    await check(client, monitor["id"])
    await edit(client, monitor["id"], url="https://example.com/other")
    await check(client, monitor["id"])
    await edit(client, monitor["id"], ignore_rules=[DATE_RULE])
    await check(client, monitor["id"])
    await sql(
        app, "UPDATE observations SET fetched_at = (SELECT MIN(fetched_at) FROM observations)"
    )
    assert await runs(client, monitor["id"]) == [
        ("baseline", 1, "first_check"),
        ("baseline", 1, "new_url"),
        ("baseline", 2, "new_settings"),
    ]
