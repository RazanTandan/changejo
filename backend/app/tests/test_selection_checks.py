"""CSS selector and XPath monitors through the API: validation, preview, checks."""

import asyncio
import multiprocessing
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.db.models import ChangeEvent, Monitor, Observation
from app.main import create_app
from app.services.extraction_runner import ExtractionRunner
from app.services.preview import WARNING_NO_TEXT
from app.tests.conftest import make_settings
from app.tests.test_checks import StubWebsite, check, count, get_json
from app.tests.test_extraction_runner import sleep_forever

CSS = "html_css_selector"
XPATH = "html_xpath"


def shop(price: str = "$10", *, banner: str = "Sale ends soon", items: int = 2) -> bytes:
    rows = "".join(f"<li>Item {i}</li>" for i in range(items))
    return (
        "<html><head><title>Shop</title></head><body>"
        f"<div class=banner>{banner}</div>"
        f"<main><h1>Kettle</h1><p id=price>{price}</p><ul>{rows}</ul></main>"
        "</body></html>"
    ).encode()


@pytest.fixture
def site() -> StubWebsite:
    website = StubWebsite()
    website.body = shop()
    return website


@asynccontextmanager
async def running_app(
    tmp_path: Path, site: StubWebsite, **overrides: Any
) -> AsyncIterator[tuple[FastAPI, AsyncClient]]:
    extraction = overrides.pop("extraction", None)
    application = create_app(
        make_settings(tmp_path, **overrides), fetcher=site, extraction=extraction
    )
    async with application.router.lifespan_context(application):
        transport = ASGITransport(app=application, raise_app_exceptions=False)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            yield application, client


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


async def create(client: AsyncClient, mode: str, expression: str, expected: int = 201) -> Any:
    response = await client.post(
        "/api/monitors",
        json={
            "name": "Kettle",
            "url": "https://shop.example/kettle",
            "check_interval_seconds": 3600,
            "extraction_mode": mode,
            "extraction_expression": expression,
        },
    )
    assert response.status_code == expected, response.text
    return response.json()


async def preview(client: AsyncClient, mode: str, expression: str | None) -> Any:
    return await client.post(
        "/api/monitors/preview",
        json={
            "url": "https://shop.example/kettle",
            "extraction_mode": mode,
            "extraction_expression": expression,
        },
    )


# --- validation when saving ----------------------------------------------------------


@pytest.mark.parametrize(
    ("mode", "expression", "message"),
    [
        (CSS, "div[", "This is not a valid CSS selector: Malformed attribute selector"),
        (XPATH, "//p[", "This is not a valid XPath 1.0 expression"),
        (XPATH, "document('/etc/passwd')", "“document()” is not an XPath 1.0 function"),
    ],
)
async def test_invalid_expressions_are_refused_when_saving(
    client: AsyncClient, app: FastAPI, mode: str, expression: str, message: str
) -> None:
    error = await create(client, mode, expression, expected=422)
    assert error["code"] == "invalid_expression"
    assert error["detail"].startswith(message)
    assert await count(app, Monitor) == 0


async def test_invalid_expression_edit_changes_nothing(client: AsyncClient) -> None:
    monitor = await create(client, CSS, "#price")
    response = await client.patch(
        f"/api/monitors/{monitor['id']}", json={"extraction_expression": "#price >"}
    )
    assert response.status_code == 422 and response.json()["code"] == "invalid_expression"
    after = await get_json(client, f"/api/monitors/{monitor['id']}")
    assert (after["extraction_expression"], after["url_revision"]) == ("#price", 1)


# --- preview ------------------------------------------------------------------------------


async def test_preview_shows_the_selected_part(client: AsyncClient) -> None:
    response = await preview(client, CSS, "#price")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["text"] == "$10"
    assert body["match_count"] == 1
    assert (body["extraction_mode"], body["extraction_expression"]) == (CSS, "#price")
    assert body["title"] == "Shop"
    assert body["warnings"] == []  # no "very little text" warning for a selected part


async def test_preview_of_an_xpath_value(client: AsyncClient) -> None:
    body = (await preview(client, XPATH, "count(//li)")).json()
    assert (body["text"], body["match_count"]) == ("2", 1)


async def test_preview_of_the_whole_page_is_unchanged(client: AsyncClient) -> None:
    body = (await preview(client, "html_full_page", None)).json()
    assert body["match_count"] is None and body["extraction_mode"] == "html_full_page"
    assert "Sale ends soon" in body["text"] and "$10" in body["text"]


async def test_preview_with_no_matches_explains_and_still_allows_saving(
    client: AsyncClient,
) -> None:
    response = await preview(client, CSS, "#old-price")
    assert response.status_code == 200
    body = response.json()
    assert (body["text"], body["match_count"]) == ("", 0)
    (warning,) = body["warnings"]
    assert "Nothing on the page matches this CSS selector" in warning
    assert "View page source" in warning
    await create(client, CSS, "#old-price")  # saving is still allowed


async def test_preview_of_matches_without_text_warns(
    client: AsyncClient, site: StubWebsite
) -> None:
    site.body = b"<html><body><div id=app></div></body></html>"
    body = (await preview(client, CSS, "#app")).json()
    assert body["match_count"] == 1 and body["warnings"] == [WARNING_NO_TEXT]


async def test_invalid_expression_is_refused_before_fetching(
    client: AsyncClient, site: StubWebsite
) -> None:
    response = await preview(client, XPATH, "$price")
    assert response.status_code == 422 and response.json()["code"] == "invalid_expression"
    assert site.calls == []


async def test_preview_extraction_errors_are_422(tmp_path: Path, site: StubWebsite) -> None:
    async with running_app(tmp_path, site, extraction_max_matches=1) as (_, client):
        response = await preview(client, CSS, "li")
    assert response.status_code == 422
    assert response.json() == {
        "code": "too_many_matches",
        "detail": "The CSS selector matches more than 1 parts of the page. Make it more specific.",
    }


async def test_preview_text_is_what_the_check_saves(client: AsyncClient) -> None:
    expected = (await preview(client, XPATH, "//main/*")).json()
    monitor = await create(client, XPATH, "//main/*")
    run = await check(client, monitor["id"])
    observation = await get_json(client, f"/api/observations/{run['observation_id']}")
    assert observation["extracted_text"] == expected["text"]
    assert observation["content_hash"] == expected["content_hash"]
    assert observation["match_count"] == expected["match_count"] == 3


# --- checks -------------------------------------------------------------------------------


async def test_only_the_selected_part_is_compared(
    client: AsyncClient, site: StubWebsite, app: FastAPI
) -> None:
    monitor = await create(client, CSS, "#price")
    assert (await check(client, monitor["id"]))["status"] == "baseline"

    site.body = shop(banner="New year sale!")  # outside the selection
    assert (await check(client, monitor["id"]))["status"] == "unchanged"

    site.body = shop(price="$12")
    run = await check(client, monitor["id"])
    assert run["status"] == "changed"
    (change,) = (await get_json(client, f"/api/monitors/{monitor['id']}/changes"))["items"]
    detail = await get_json(client, f"/api/changes/{change['id']}")
    assert "-$10" in detail["diff_text"] and "+$12" in detail["diff_text"]
    assert "sale" not in detail["diff_text"].lower()
    assert await count(app, ChangeEvent) == 1


async def test_xpath_value_change_is_detected(client: AsyncClient, site: StubWebsite) -> None:
    monitor = await create(client, XPATH, "count(//li)")
    await check(client, monitor["id"])
    site.body = shop(items=3)
    run = await check(client, monitor["id"])
    assert run["status"] == "changed"
    observation = await get_json(client, f"/api/observations/{run['observation_id']}")
    assert observation["extracted_text"] == "3"


async def test_no_matches_fails_and_keeps_the_last_text(
    client: AsyncClient, site: StubWebsite, app: FastAPI
) -> None:
    monitor = await create(client, CSS, "#price")
    baseline = await check(client, monitor["id"])

    site.body = b"<html><body><main>Redesigned page</main></body></html>"
    run = await check(client, monitor["id"])
    assert run["status"] == "failed" and run["error_code"] == "no_matches"
    assert run["error_message"] == (
        "Nothing on the page matches the CSS selector. The page may have changed its "
        "layout; the last saved text is kept."
    )
    assert run["http_status_code"] == 200 and run["observation_id"] is None
    after = await get_json(client, f"/api/monitors/{monitor['id']}")
    assert after["last_status"] == "failed" and after["last_error"] == run["error_message"]
    assert after["last_success_at"] is not None
    assert await count(app, Observation) == 1 and await count(app, ChangeEvent) == 0

    # When the part is back, it is compared with the text from before.
    site.body = shop()
    run = await check(client, monitor["id"])
    assert run["status"] == "unchanged"
    assert run["observation_id"] is None or run["observation_id"] == baseline["observation_id"]


async def test_no_matches_on_the_first_check_saves_no_baseline(
    client: AsyncClient, app: FastAPI
) -> None:
    monitor = await create(client, XPATH, "//article")
    run = await check(client, monitor["id"])
    assert (run["status"], run["error_code"]) == ("failed", "no_matches")
    assert "matches the XPath" in run["error_message"]
    assert await count(app, Observation) == 0


async def test_a_slow_expression_fails_the_check(tmp_path: Path, site: StubWebsite) -> None:
    site.body = b"<html><body>" + b"<p>x</p>" * 20_000 + b"</body></html>"
    async with running_app(tmp_path, site, extraction_timeout_seconds=0.5) as (app, client):
        monitor = await create(client, XPATH, "//p[count(preceding::p) < 3]")
        run = await check(client, monitor["id"])
        assert (run["status"], run["error_code"]) == ("failed", "extraction_timeout")
        assert await count(app, Observation) == 0
    assert not multiprocessing.active_children()


async def test_stopping_a_check_stops_its_worker(tmp_path: Path, site: StubWebsite) -> None:
    stuck = ExtractionRunner(
        max_chars=10_000, max_matches=10, timeout_seconds=60, max_workers=1, target=sleep_forever
    )
    async with running_app(tmp_path, site, extraction=stuck) as (app, client):
        monitor = await create(client, CSS, "#price")
        task = asyncio.create_task(app.state.check_runner.run_check(monitor["id"]))
        await wait_for(lambda: bool(multiprocessing.active_children()))
        task.cancel()  # what stopping the scheduler does at shutdown
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not multiprocessing.active_children()
        (run,) = (await get_json(client, f"/api/monitors/{monitor['id']}/checks"))["items"]
        assert (run["status"], run["error_code"]) == ("failed", "interrupted")


async def wait_for(condition: Callable[[], bool], seconds: float = 30) -> None:
    for _ in range(int(seconds / 0.05)):
        if condition():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("condition not reached")
