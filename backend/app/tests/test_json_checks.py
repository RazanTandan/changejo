"""JSON monitors through the API: validation, preview, checks (V2-3)."""

import json
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient

from app.db.models import ChangeEvent, Monitor, Observation
from app.services.preview import WARNING_NO_JSON_MATCHES
from app.services.safe_fetcher import FetchError
from app.tests.test_checks import StubWebsite, check, count, get_json
from app.tests.test_selection_checks import app, app_client, client, running_app

__all__ = ["app", "app_client", "client", "running_app"]  # fixtures used below

WHOLE = "json_full"
PATH = "json_path"
URL = "https://api.example/releases"


def document(version: str = "2.4.1", *, downloads: int = 10, extra: str = "a") -> bytes:
    return json.dumps(
        {
            "version": version,
            "downloads": downloads,
            "releases": [{"tag_name": f"v{version}", "assets": 3}],
            "meta": {"generated": extra},
        }
    ).encode()


@pytest.fixture
def site() -> StubWebsite:
    website = StubWebsite()
    website.body = document()
    website.content_type = "application/json"
    return website


async def create(
    client: AsyncClient, mode: str, expression: str | None = None, expected: int = 201
) -> Any:
    fields: dict[str, Any] = {
        "name": "Releases",
        "url": URL,
        "check_interval_seconds": 3600,
        "extraction_mode": mode,
    }
    if expression is not None:
        fields["extraction_expression"] = expression
    response = await client.post("/api/monitors", json=fields)
    assert response.status_code == expected, response.text
    return response.json()


async def preview(client: AsyncClient, mode: str, expression: str | None = None) -> Any:
    return await client.post(
        "/api/monitors/preview",
        json={"url": URL, "extraction_mode": mode, "extraction_expression": expression},
    )


async def saved_text(client: AsyncClient, run: dict[str, Any]) -> str:
    observation = await get_json(client, f"/api/observations/{run['observation_id']}")
    text: str = observation["extracted_text"]
    return text


# --- validation when saving ---------------------------------------------------------


async def test_whole_json_takes_no_expression(client: AsyncClient, app: FastAPI) -> None:
    error = await create(client, WHOLE, "$.version", expected=422)
    assert "does not use an expression" in error["detail"]
    assert await count(app, Monitor) == 0


async def test_jsonpath_needs_an_expression(client: AsyncClient) -> None:
    error = await create(client, PATH, expected=422)
    assert "needs an expression" in error["detail"]


@pytest.mark.parametrize(
    ("expression", "message"),
    [
        ("$[", "unexpected end of query at character 3"),
        ("version", "unexpected 'version' at character 1"),
        ('$[?match(@.version, "2.*")]', "regular-expression functions are not supported"),
    ],
)
async def test_invalid_jsonpath_is_refused_when_saving(
    client: AsyncClient, app: FastAPI, expression: str, message: str
) -> None:
    error = await create(client, PATH, expression, expected=422)
    assert error["code"] == "invalid_expression"
    assert error["detail"].startswith("This is not a valid JSONPath expression: ")
    assert message in error["detail"]
    assert await count(app, Monitor) == 0


# --- preview ------------------------------------------------------------------------


async def test_preview_of_the_whole_json(client: AsyncClient, site: StubWebsite) -> None:
    response = await preview(client, WHOLE)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["text"] == json.dumps(json.loads(document()), indent=2, sort_keys=True)
    assert body["match_count"] is None
    assert body["title"] is None
    assert body["warnings"] == []
    assert site.accepts == ["json"]


async def test_preview_of_jsonpath_values(client: AsyncClient) -> None:
    body = (await preview(client, PATH, "$.releases[0].tag_name")).json()
    assert (body["text"], body["match_count"]) == ('"v2.4.1"', 1)
    assert (body["extraction_mode"], body["extraction_expression"]) == (
        PATH,
        "$.releases[0].tag_name",
    )
    assert body["warnings"] == []


async def test_preview_with_no_jsonpath_matches_warns(client: AsyncClient) -> None:
    body = (await preview(client, PATH, "$.changelog")).json()
    assert (body["text"], body["match_count"]) == ("", 0)
    assert body["warnings"] == [WARNING_NO_JSON_MATCHES]
    await create(client, PATH, "$.changelog")  # saving is still allowed


async def test_invalid_jsonpath_is_refused_before_fetching(
    client: AsyncClient, site: StubWebsite
) -> None:
    response = await preview(client, PATH, "$.a b")
    assert response.status_code == 422 and response.json()["code"] == "invalid_expression"
    assert site.calls == []


async def test_preview_of_a_response_that_is_not_json(
    client: AsyncClient, site: StubWebsite
) -> None:
    site.body = b"<html><body>Login required</body></html>"
    response = await preview(client, WHOLE)
    assert response.status_code == 422
    assert response.json()["code"] == "invalid_json"
    assert "not valid JSON" in response.json()["detail"]


async def test_preview_reports_the_wrong_content_type(
    client: AsyncClient, site: StubWebsite
) -> None:
    site.error = FetchError("unsupported_content_type", "This URL returned an HTML page")
    response = await preview(client, PATH, "$.version")
    assert response.status_code == 502  # a fetch problem, as in V1
    assert response.json() == {
        "code": "unsupported_content_type",
        "detail": "This URL returned an HTML page",
    }


async def test_html_modes_still_ask_for_html(client: AsyncClient, site: StubWebsite) -> None:
    site.body = b"<html><body><p id=v>1</p></body></html>"
    await preview(client, "html_full_page")
    await preview(client, "html_css_selector", "#v")
    assert site.accepts == ["html", "html"]


async def test_preview_text_is_what_the_check_saves(client: AsyncClient) -> None:
    for mode, expression in ((WHOLE, None), (PATH, "$..assets")):
        expected = (await preview(client, mode, expression)).json()
        monitor = await create(client, mode, expression)
        run = await check(client, monitor["id"])
        observation = await get_json(client, f"/api/observations/{run['observation_id']}")
        assert observation["extracted_text"] == expected["text"]
        assert observation["content_hash"] == expected["content_hash"]
        assert observation["match_count"] == expected["match_count"]
        assert observation["extraction_mode"] == mode


# --- checks -------------------------------------------------------------------------


async def test_whole_json_ignores_key_order_and_whitespace(
    client: AsyncClient, site: StubWebsite, app: FastAPI
) -> None:
    monitor = await create(client, WHOLE)
    assert (await check(client, monitor["id"]))["status"] == "baseline"

    reordered = json.loads(document())
    site.body = json.dumps(dict(reversed(list(reordered.items()))), indent=4).encode()
    assert (await check(client, monitor["id"]))["status"] == "unchanged"

    site.body = document(downloads=11)
    run = await check(client, monitor["id"])
    assert run["status"] == "changed"
    (change,) = (await get_json(client, f"/api/monitors/{monitor['id']}/changes"))["items"]
    detail = await get_json(client, f"/api/changes/{change['id']}")
    assert '-  "downloads": 10,' in detail["diff_text"]
    assert '+  "downloads": 11,' in detail["diff_text"]
    assert await count(app, ChangeEvent) == 1


async def test_jsonpath_compares_only_the_selected_values(
    client: AsyncClient, site: StubWebsite, app: FastAPI
) -> None:
    monitor = await create(client, PATH, "$.version")
    assert (await check(client, monitor["id"]))["status"] == "baseline"
    assert site.accepts == ["json"]

    site.body = document(downloads=500, extra="b")  # outside the selection
    assert (await check(client, monitor["id"]))["status"] == "unchanged"

    site.body = document("2.5.0")
    run = await check(client, monitor["id"])
    assert run["status"] == "changed"
    assert await saved_text(client, run) == '"2.5.0"'
    observation = await get_json(client, f"/api/observations/{run['observation_id']}")
    assert observation["extractor_version"] == "jsonpath-1"
    assert observation["extraction_expression"] == "$.version"


async def test_a_value_changing_type_is_a_change(client: AsyncClient, site: StubWebsite) -> None:
    monitor = await create(client, PATH, "$.downloads")
    await check(client, monitor["id"])
    site.body = document().replace(b'"downloads": 10', b'"downloads": "10"')
    run = await check(client, monitor["id"])
    assert run["status"] == "changed"
    assert await saved_text(client, run) == '"10"'


async def test_no_jsonpath_matches_fails_and_keeps_the_last_text(
    client: AsyncClient, site: StubWebsite, app: FastAPI
) -> None:
    monitor = await create(client, PATH, "$.releases[0].tag_name")
    await check(client, monitor["id"])

    site.body = b'{"data": {"releases": []}}'
    run = await check(client, monitor["id"])
    assert (run["status"], run["error_code"]) == ("failed", "no_matches")
    assert run["error_message"] == (
        "Nothing in the JSON matches the JSONPath. The response may have changed its "
        "structure; the last saved text is kept."
    )
    assert await count(app, Observation) == 1 and await count(app, ChangeEvent) == 0

    site.body = document()
    assert (await check(client, monitor["id"]))["status"] == "unchanged"


async def test_invalid_json_fails_the_check_and_keeps_the_last_text(
    client: AsyncClient, site: StubWebsite, app: FastAPI
) -> None:
    monitor = await create(client, WHOLE)
    await check(client, monitor["id"])

    site.body = b'{"version": "2.4.1", "version": "2.5.0"}'
    run = await check(client, monitor["id"])
    assert (run["status"], run["error_code"]) == ("failed", "invalid_json")
    assert "same key more than once" in run["error_message"]
    after = await get_json(client, f"/api/monitors/{monitor['id']}")
    assert after["last_status"] == "failed"
    assert await count(app, Observation) == 1 and await count(app, ChangeEvent) == 0

    site.body = document()
    assert (await check(client, monitor["id"]))["status"] == "unchanged"


async def test_too_many_jsonpath_matches_fails(tmp_path: Any, site: StubWebsite) -> None:
    site.body = json.dumps({"items": list(range(5))}).encode()
    async with running_app(tmp_path, site, extraction_max_matches=4) as (app, client):
        monitor = await create(client, PATH, "$.items[*]")
        run = await check(client, monitor["id"])
        assert (run["status"], run["error_code"]) == ("failed", "too_many_matches")
        assert run["error_message"] == (
            "The JSONPath matches more than 4 values. Make it more specific."
        )
        assert await count(app, Observation) == 0


async def test_switching_a_page_monitor_to_json_starts_a_new_baseline(
    client: AsyncClient, site: StubWebsite
) -> None:
    site.body = b"<html><body><p>Version 2.4.1</p></body></html>"
    site.content_type = "text/html"
    monitor = await create(client, "html_full_page")
    await check(client, monitor["id"])

    site.body = document()
    site.content_type = "application/json"
    response = await client.patch(
        f"/api/monitors/{monitor['id']}",
        json={"extraction_mode": PATH, "extraction_expression": "$.version"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["url_revision"] == 2
    run = await check(client, monitor["id"])
    assert run["status"] == "baseline"
    assert site.accepts == ["html", "json"]
