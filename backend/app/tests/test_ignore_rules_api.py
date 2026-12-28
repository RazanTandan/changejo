"""V3 ignore rules through checks, the monitor API and the preview."""

import asyncio
from collections.abc import AsyncIterator
from multiprocessing.connection import Connection
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.db.models import Observation
from app.main import create_app
from app.services.extraction_config import FULL_PAGE
from app.services.extraction_errors import ExtractionError
from app.services.extraction_runner import ExtractionRunner
from app.services.ignore_rules import IgnoreRule
from app.tests.conftest import make_settings
from app.tests.test_checks import StubWebsite, check, count, get_json
from app.tests.test_comparison_settings import latest_observation, patch, versions


@pytest.fixture
def site() -> StubWebsite:
    website = StubWebsite()
    website.body = shop("10:41", "3")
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


def shop(time: str, stock: str) -> bytes:
    return (
        "<html><body><main><h1>Shoes</h1><p class='time'>Updated "
        f"{time}</p><p>In stock: {stock}</p></main></body></html>"
    ).encode()


DATE_RULE = {"kind": "css", "expression": ".time"}


async def create(client: AsyncClient, expected: int = 201, **fields: Any) -> dict[str, Any]:
    body = {"name": "Shop", "url": "https://example.com/shop", "check_interval_seconds": 3600}
    response = await client.post("/api/monitors", json={**body, **fields})
    assert response.status_code == expected, response.text
    data: dict[str, Any] = response.json()
    return data


# --- checks -----------------------------------------------------------------------


async def test_changes_inside_ignored_parts_are_not_changes(
    client: AsyncClient, site: StubWebsite
) -> None:
    monitor = await create(client, ignore_rules=[DATE_RULE])
    assert monitor["ignore_rules"] == [DATE_RULE]
    assert monitor["settings_version"] == 1
    assert (await check(client, monitor["id"]))["status"] == "baseline"

    saved = await latest_observation(client, monitor["id"])
    assert "Updated 10:41" in saved["extracted_text"]  # what was fetched is kept
    assert saved["comparison_text"] == "Shoes\n\nIn stock: 3"
    assert saved["ignore_rules"] == [{**DATE_RULE, "match_count": 1}]

    site.body = shop("10:52", "3")  # only the ignored time changed
    run = await check(client, monitor["id"])
    assert (run["status"], run["observation_id"]) == ("unchanged", saved["id"])

    site.body = shop("11:03", "2")  # a real change
    assert (await check(client, monitor["id"]))["status"] == "changed"
    changes = (await get_json(client, f"/api/monitors/{monitor['id']}/changes"))["items"]
    change = await get_json(client, f"/api/changes/{changes[0]['id']}")
    # The diff shows exactly what was compared: never the ignored time.
    assert "-In stock: 3" in change["diff_text"].splitlines()
    assert "+In stock: 2" in change["diff_text"].splitlines()
    assert "Updated" not in change["diff_text"]
    assert (change["added_lines"], change["removed_lines"]) == (1, 1)


async def test_without_rules_nothing_extra_is_stored(client: AsyncClient) -> None:
    monitor = await create(client)
    await check(client, monitor["id"])
    saved = await latest_observation(client, monitor["id"])
    assert (saved["comparison_text"], saved["ignore_rules"]) == (None, [])


async def test_a_rule_matching_nothing_stores_the_text_once(
    app: FastAPI, client: AsyncClient
) -> None:
    monitor = await create(client, ignore_rules=[{"kind": "css", "expression": ".banner"}])
    await check(client, monitor["id"])
    saved = await latest_observation(client, monitor["id"])
    # Nothing removed: the compared text is the extracted one, not a copy.
    assert saved["comparison_text"] is None
    assert saved["ignore_rules"] == [{"kind": "css", "expression": ".banner", "match_count": 0}]


async def test_rules_removing_everything_fail_the_check(
    app: FastAPI, client: AsyncClient, site: StubWebsite
) -> None:
    monitor = await create(client, ignore_rules=[{"kind": "css", "expression": ".time"}])
    await check(client, monitor["id"])
    await patch(client, monitor["id"], ignore_rules=[{"kind": "css", "expression": "main"}])
    run = await check(client, monitor["id"])
    assert (run["status"], run["error_code"]) == ("failed", "all_content_ignored")
    assert run["failure_category"] == "all_ignored"
    assert run["temporary_failure"] is False and run["retry_at"] is None
    assert "removed everything" in run["error_message"]
    # Never an empty baseline: only the first version is saved.
    assert await count(app, Observation) == 1


async def test_an_empty_page_with_rules_is_not_everything_ignored(
    client: AsyncClient, site: StubWebsite
) -> None:
    site.body = b"<html><body></body></html>"
    monitor = await create(client, ignore_rules=[DATE_RULE])
    assert (await check(client, monitor["id"]))["status"] == "baseline"


@pytest.mark.parametrize(
    ("mode", "expression", "rule", "body"),
    [
        ("html_xpath", "//main", {"kind": "xpath", "expression": "//p[@class='time']"}, None),
        ("html_css_selector", "main", {"kind": "xpath", "expression": "//p[1]"}, None),
        ("json_full", None, {"kind": "jsonpath", "expression": "$..seen"}, "json"),
        ("json_path", "$.items[*]", {"kind": "jsonpath", "expression": "$..seen"}, "json"),
    ],
)
async def test_rules_work_with_every_mode(
    client: AsyncClient,
    site: StubWebsite,
    mode: str,
    expression: str | None,
    rule: dict[str, str],
    body: str | None,
) -> None:
    def response(n: int) -> bytes:
        if body is None:
            return shop(f"10:{n}", "3")
        items = f'[{{"id": 1, "seen": {n}}}, {{"id": 2, "seen": {n}}}]'
        return f'{{"updated": "10:00", "items": {items}}}'.encode()

    if body:
        site.content_type = "application/json"
    site.body = response(41)
    monitor = await create(
        client, extraction_mode=mode, extraction_expression=expression, ignore_rules=[rule]
    )
    assert (await check(client, monitor["id"]))["status"] == "baseline"
    site.body = response(52)
    assert (await check(client, monitor["id"]))["status"] == "unchanged"
    saved = await latest_observation(client, monitor["id"])
    assert saved["ignore_rules"][0]["match_count"] >= 1
    assert saved["comparison_text"] is not None


async def test_an_xpath_rule_selecting_text_fails_the_check(
    client: AsyncClient,
) -> None:
    rule = {"kind": "xpath", "expression": "//p/text()"}
    monitor = await create(client, ignore_rules=[rule])  # valid syntax: saved
    run = await check(client, monitor["id"])
    assert (run["status"], run["error_code"]) == ("failed", "invalid_expression")
    assert run["error_message"].startswith("Ignore rule 1: an XPath ignore rule must select")


# --- editing rules ----------------------------------------------------------------


async def test_changing_rules_is_a_new_settings_version_and_baseline(
    app: FastAPI, client: AsyncClient, site: StubWebsite
) -> None:
    monitor = await create(client)
    await check(client, monitor["id"])

    response = await patch(client, monitor["id"], ignore_rules=[DATE_RULE])
    updated = response.json()
    assert (updated["settings_version"], updated["url_revision"]) == (2, 2)
    assert updated["ignore_rules"] == [DATE_RULE]
    assert updated["last_status"] == "pending"
    assert (await check(client, monitor["id"]))["status"] == "baseline"

    # The same rules again, or other edits: no new version.
    await patch(client, monitor["id"], ignore_rules=[DATE_RULE], name="Renamed")
    await patch(client, monitor["id"], url="https://example.com/other")
    assert (await get_json(client, f"/api/monitors/{monitor['id']}"))["settings_version"] == 2

    # A selector edit keeps the rules; [] removes them.
    await patch(
        client, monitor["id"], extraction_mode="html_css_selector", extraction_expression="p"
    )
    detail = await get_json(client, f"/api/monitors/{monitor['id']}")
    assert (detail["settings_version"], detail["ignore_rules"]) == (3, [DATE_RULE])
    await patch(client, monitor["id"], ignore_rules=[])
    detail = await get_json(client, f"/api/monitors/{monitor['id']}")
    assert (detail["settings_version"], detail["ignore_rules"]) == (4, [])
    assert [v[0] for v in await versions(app, monitor["id"])] == [1, 2, 3, 4]


async def test_rules_of_the_wrong_kind_block_a_switch_to_json(client: AsyncClient) -> None:
    monitor = await create(client, ignore_rules=[DATE_RULE])
    response = await patch(client, monitor["id"], extraction_mode="json_full")
    assert response.status_code == 422
    assert "Ignore rule 1 is a CSS selector" in response.json()["detail"]
    # Replacing the rules in the same edit works.
    response = await patch(
        client,
        monitor["id"],
        extraction_mode="json_full",
        ignore_rules=[{"kind": "jsonpath", "expression": "$.updated"}],
    )
    assert response.status_code == 200, response.text


@pytest.mark.parametrize(
    ("rules", "status", "code"),
    [
        ([{"kind": "css", "expression": "p["}], 422, "invalid_expression"),
        ([{"kind": "regex", "expression": "a"}], 422, "validation_error"),
        ([{"kind": "css", "expression": "p\tq"}], 422, "validation_error"),
        ([{"kind": "css", "expression": "p" * 1001}], 422, "validation_error"),
        ([{"kind": "css", "expression": "p", "extra": 1}], 422, "validation_error"),
        ([{"kind": "css", "expression": f".a{i}"} for i in range(21)], 422, "validation_error"),
    ],
)
async def test_invalid_rules_are_refused_on_save(
    app: FastAPI, client: AsyncClient, rules: list[dict[str, Any]], status: int, code: str
) -> None:
    response = await client.post(
        "/api/monitors",
        json={"name": "S", "url": "https://example.com/", "check_interval_seconds": 3600}
        | {"ignore_rules": rules},
    )
    assert response.status_code == status, response.text
    assert response.json()["code"] == code
    monitor = await create(client)
    response = await patch(client, monitor["id"], ignore_rules=rules)
    assert response.status_code == status
    assert (await get_json(client, f"/api/monitors/{monitor['id']}"))["settings_version"] == 1


async def test_the_monitor_list_shows_each_monitors_rules(client: AsyncClient) -> None:
    first = await create(client, ignore_rules=[DATE_RULE])
    second = await create(client)
    await patch(client, second["id"], ignore_rules=[{"kind": "xpath", "expression": "//h1"}])
    items = (await get_json(client, "/api/monitors"))["items"]
    by_id = {item["id"]: item for item in items}
    assert by_id[first["id"]]["ignore_rules"] == [DATE_RULE]
    assert by_id[second["id"]]["settings_version"] == 2
    assert by_id[second["id"]]["ignore_rules"] == [{"kind": "xpath", "expression": "//h1"}]


# --- preview ----------------------------------------------------------------------


async def preview(client: AsyncClient, **fields: Any) -> Any:
    return await client.post(
        "/api/monitors/preview", json={"url": "https://example.com/shop", **fields}
    )


async def test_the_preview_shows_what_each_rule_removes(client: AsyncClient) -> None:
    response = await preview(
        client, ignore_rules=[DATE_RULE, {"kind": "xpath", "expression": "//aside"}]
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["text"] == "Shoes\n\nUpdated 10:41\n\nIn stock: 3"
    assert data["comparison_text"] == "Shoes\n\nIn stock: 3"
    assert data["comparison_text_length"] == len("Shoes\n\nIn stock: 3")
    assert data["ignore_rules"] == [
        {**DATE_RULE, "match_count": 1},
        {"kind": "xpath", "expression": "//aside", "match_count": 0},
    ]
    assert any("Ignore rule 2 (XPath //aside) removes nothing" in w for w in data["warnings"])


async def test_the_preview_without_rules_has_no_comparison_text(client: AsyncClient) -> None:
    data = (await preview(client)).json()
    assert (data["comparison_text"], data["ignore_rules"]) == (None, [])
    assert data["comparison_text_length"] == len(data["text"])


async def test_the_preview_warns_when_rules_remove_everything(client: AsyncClient) -> None:
    data = (await preview(client, ignore_rules=[{"kind": "css", "expression": "body"}])).json()
    assert data["comparison_text"] == ""
    assert any("remove everything" in w for w in data["warnings"])


async def test_an_invalid_rule_is_refused_before_fetching(
    client: AsyncClient, site: StubWebsite
) -> None:
    response = await preview(client, ignore_rules=[{"kind": "css", "expression": "p["}])
    assert response.status_code == 422
    assert response.json()["code"] == "invalid_expression"
    assert site.calls == []


async def test_a_rule_failing_on_the_page_is_a_preview_error(client: AsyncClient) -> None:
    response = await preview(client, ignore_rules=[{"kind": "xpath", "expression": "count(//p)"}])
    assert response.status_code == 422
    assert response.json()["code"] == "invalid_expression"


# --- worker -------------------------------------------------------------------------


def never_answers(conn: Connection, *args: object) -> None:
    conn.send("ready")
    import time

    time.sleep(60)


async def test_rules_on_the_whole_page_run_in_the_time_limited_worker() -> None:
    runner = ExtractionRunner(
        max_chars=1000, max_matches=10, timeout_seconds=0.5, max_workers=1, target=never_answers
    )
    page = shop("10:41", "3")
    # Without rules the whole page is read in a thread, as in V1...
    content = await runner.run(page, "utf-8", FULL_PAGE)
    assert "Shoes" in content.text
    # ...with rules (expressions too) in the worker, so its time limit applies.
    with pytest.raises(ExtractionError) as caught:
        await asyncio.wait_for(
            runner.run(page, "utf-8", FULL_PAGE, (IgnoreRule("css", "p"),)), timeout=30
        )
    assert caught.value.code == "extraction_timeout"
