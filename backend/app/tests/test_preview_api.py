"""Preview endpoint: fetch + extract, nothing saved."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from aiohttp import web
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.main import create_app
from app.services.address_policy import AddressPolicy
from app.services.content import process_html
from app.services.preview import WARNING_LITTLE_TEXT
from app.services.safe_fetcher import (
    Accept,
    FetchError,
    FetchLimits,
    FetchResult,
    SafeFetcher,
    Validators,
)
from app.tests.conftest import make_settings


class StubFetcher(SafeFetcher):
    """Returns a canned response or error; never touches the network."""

    def __init__(self) -> None:
        super().__init__(FetchLimits(), AddressPolicy())
        self.body = b"<html><head><title>Docs</title></head><body><p>Hello</p></body></html>"
        self.error: FetchError | None = None
        self.calls: list[str] = []

    async def fetch(
        self, url: str, *, accept: Accept = "html", validators: Validators | None = None
    ) -> FetchResult:
        assert validators is None  # a preview is never a conditional request
        self.calls.append(url)
        if self.error:
            raise self.error
        return FetchResult(
            requested_url=url,
            final_url=url,
            status_code=200,
            content_type="text/html",
            charset="utf-8",
            body=self.body,
            response_bytes=len(self.body),
            redirect_count=0,
            duration_ms=5,
        )


@pytest.fixture
def stub() -> StubFetcher:
    return StubFetcher()


@asynccontextmanager
async def make_client(app: FastAPI) -> AsyncIterator[AsyncClient]:
    # A context manager (not a bare generator) so startup/shutdown always pair
    # up, even when an assertion fails inside the "async with" block.
    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app, raise_app_exceptions=False)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            yield client


@pytest.fixture
async def preview_client(tmp_path: Path, stub: StubFetcher) -> AsyncIterator[AsyncClient]:
    app = create_app(make_settings(tmp_path, max_extracted_text_chars=1_000), fetcher=stub)
    async with make_client(app) as client:
        yield client


async def preview(client: AsyncClient, url: str = "https://example.com/docs") -> dict[str, object]:
    response = await client.post("/api/monitors/preview", json={"url": url})
    assert response.status_code == 200, response.text
    data: dict[str, object] = response.json()
    return data


async def test_preview_returns_text_title_and_hash(
    preview_client: AsyncClient, stub: StubFetcher
) -> None:
    data = await preview(preview_client)
    assert data["title"] == "Docs"
    assert data["text"] == "Hello"
    assert data["text_length"] == 5
    assert data["status_code"] == 200
    assert data["final_url"] == "https://example.com/docs"
    expected = process_html(stub.body, "utf-8", max_chars=1_000).content_hash
    assert data["content_hash"] == expected
    assert data["warnings"] == [WARNING_LITTLE_TEXT.format(length=5)]


async def test_little_text_warns_but_normal_page_does_not(
    preview_client: AsyncClient, stub: StubFetcher
) -> None:
    stub.body = b"<body><p>Happening now. Join today. Sign in.</p></body>"
    data = await preview(preview_client)
    assert any("probably loads its content with JavaScript" in w for w in data["warnings"])  # type: ignore[attr-defined]
    stub.body = ("<body><p>" + "Real article text. " * 30 + "</p></body>").encode()
    data = await preview(preview_client)
    assert data["warnings"] == []


async def test_preview_saves_nothing(preview_client: AsyncClient) -> None:
    await preview(preview_client)
    assert (await preview_client.get("/api/monitors")).json()["total"] == 0


async def test_empty_page_warns_about_javascript(
    preview_client: AsyncClient, stub: StubFetcher
) -> None:
    stub.body = b'<html><body><div id="root"></div><script>render()</script></body></html>'
    data = await preview(preview_client)
    assert data["text"] == ""
    assert len(data["warnings"]) == 1  # type: ignore[arg-type]
    assert "JavaScript" in data["warnings"][0]  # type: ignore[index]


async def test_enable_javascript_notice_warns(
    preview_client: AsyncClient, stub: StubFetcher
) -> None:
    stub.body = b"<body><p>You need to enable JavaScript to run this app.</p></body>"
    data = await preview(preview_client)
    assert any("needs JavaScript" in w for w in data["warnings"])  # type: ignore[attr-defined]


async def test_text_over_the_limit_is_truncated_and_warned(
    preview_client: AsyncClient, stub: StubFetcher
) -> None:
    stub.body = ("<body>" + "<p>Sentence number here.</p>" * 200 + "</body>").encode()
    data = await preview(preview_client)
    assert data["text_truncated_by_limit"] is True
    assert int(data["text_length"]) <= 1_000  # type: ignore[call-overload]
    assert any("1000 characters" in w for w in data["warnings"])  # type: ignore[attr-defined]


async def test_preview_text_is_capped_for_display(tmp_path: Path, stub: StubFetcher) -> None:
    stub.body = (
        "<body>" + "".join(f"<p>{i:06d} " + "y" * 90 + "</p>" for i in range(400)) + "</body>"
    ).encode()
    app = create_app(make_settings(tmp_path), fetcher=stub)  # default 500k limit
    async with make_client(app) as client:
        data = await preview(client)
        assert data["text_preview_truncated"] is True
        assert len(str(data["text"])) == 20_000
        assert int(data["text_length"]) > 20_000  # type: ignore[call-overload]


@pytest.mark.parametrize(
    ("code", "status"),
    [
        ("invalid_url", 422),
        ("blocked_destination", 422),
        ("timeout", 502),
        ("http_error", 502),
        ("tls_error", 502),
        ("unsupported_content_type", 502),
        ("response_too_large", 502),
    ],
)
async def test_fetch_errors_map_to_clear_api_errors(
    preview_client: AsyncClient, stub: StubFetcher, code: str, status: int
) -> None:
    stub.error = FetchError(code, f"message for {code}")
    response = await preview_client.post("/api/monitors/preview", json={"url": "https://x.test/"})
    assert response.status_code == status
    assert response.json() == {"detail": f"message for {code}", "code": code}


async def test_preview_request_validation(preview_client: AsyncClient, stub: StubFetcher) -> None:
    for body in ({}, {"url": ""}, {"url": "https://x.test/", "headers": {"Cookie": "a"}}):
        response = await preview_client.post("/api/monitors/preview", json=body)
        assert response.status_code == 422, body
    assert stub.calls == []


# --- end to end with the real fetcher and a real local server ------------------------


async def test_preview_end_to_end_with_real_fetcher(tmp_path: Path) -> None:
    async def page(request: web.Request) -> web.Response:
        html = """<html><head><title>Release notes</title><script>x()</script></head>
        <body><h1>v2.0</h1><p>Added <b>dark mode</b>.</p></body></html>"""
        return web.Response(text=html, content_type="text/html")

    server_app = web.Application()
    server_app.router.add_get("/", page)
    runner = web.AppRunner(server_app, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
    try:
        fetcher = SafeFetcher(
            FetchLimits(),
            AddressPolicy(test_allowed_endpoints=frozenset({("127.0.0.1", port)})),
        )
        app = create_app(make_settings(tmp_path), fetcher=fetcher)
        async with make_client(app) as client:
            data = await preview(client, f"http://127.0.0.1:{port}/")
            assert data["title"] == "Release notes"
            assert data["text"] == "v2.0\n\nAdded dark mode."

            # The real app's default fetcher blocks the same loopback URL.
            default_app = create_app(make_settings(tmp_path / "other"))
            async with make_client(default_app) as default_client:
                response = await default_client.post(
                    "/api/monitors/preview", json={"url": f"http://127.0.0.1:{port}/"}
                )
                assert response.status_code == 422
                assert response.json()["code"] == "blocked_destination"
    finally:
        await runner.cleanup()
