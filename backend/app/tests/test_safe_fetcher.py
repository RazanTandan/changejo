"""Security and behaviour tests for the safe fetcher (handoff section 5.7).

Real HTTP/HTTPS servers run on 127.0.0.1. Loopback is blocked by the policy,
so tests that need to reach a server list its exact (ip, port) in the
test-only allow-list. A separate "victim" server is never allow-listed: it
stands for a private/internal service, and tests assert it got ZERO requests.
DNS is replaced by a fake resolver to stage attacks (private answers, mixed
answers, rebinding). Where no connection may happen at all, ``no_network``
makes any attempt to open an HTTP session fail the test.
"""

import asyncio
import gzip
import logging
import ssl
import zlib
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import aiohttp
import pytest
import trustme
from aiohttp import web

from app.services.address_policy import AddressPolicy
from app.services.safe_fetcher import (
    USER_AGENT,
    Accept,
    FetchError,
    FetchLimits,
    SafeFetcher,
    _PinnedResolver,
    system_resolve,
)

Handler = Callable[[web.Request], Awaitable[web.StreamResponse]]


# --- test servers -------------------------------------------------------------


@dataclass
class Server:
    port: int
    base: str
    hits: list[web.Request] = field(default_factory=list)

    def url(self, path: str = "/", host: str = "127.0.0.1") -> str:
        scheme = self.base.split(":", 1)[0]
        return f"{scheme}://{host}:{self.port}{path}"


class Servers:
    def __init__(self) -> None:
        self._runners: list[web.AppRunner] = []

    async def start(
        self, routes: dict[str, Handler], ssl_context: ssl.SSLContext | None = None
    ) -> Server:
        server = Server(port=0, base="")

        @web.middleware
        async def record(request: web.Request, handler: Handler) -> web.StreamResponse:
            server.hits.append(request)
            return await handler(request)

        app = web.Application(middlewares=[record])
        for path, handler in routes.items():
            app.router.add_route("GET", path, handler)
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0, ssl_context=ssl_context)
        await site.start()
        self._runners.append(runner)
        port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
        server.port = port
        server.base = f"{'https' if ssl_context else 'http'}://127.0.0.1:{port}"
        return server

    async def close(self) -> None:
        for runner in self._runners:
            await runner.cleanup()


@pytest.fixture
async def servers() -> AsyncIterator[Servers]:
    s = Servers()
    yield s
    await s.close()


async def html(request: web.Request) -> web.Response:
    return web.Response(text="<html><body><p>Hello</p></body></html>", content_type="text/html")


@pytest.fixture
async def victim(servers: Servers) -> Server:
    """A private/internal service. Tests assert it is never contacted."""
    return await servers.start({"/{tail:.*}": html})


@pytest.fixture
async def public(servers: Servers) -> Server:
    """Stands for a public website (allow-listed explicitly in each fetcher)."""
    return await servers.start({"/": html, "/page": html})


# --- fetcher helpers ----------------------------------------------------------


class FakeDNS:
    def __init__(self, answers: dict[str, list[str] | list[list[str]]] | None = None) -> None:
        self.answers = answers or {}
        self.calls: list[str] = []

    async def __call__(self, host: str, port: int) -> list[str]:
        self.calls.append(host)
        answer = self.answers.get(host)
        if answer is None:
            raise OSError("NXDOMAIN")
        if answer and isinstance(answer[0], list):  # sequence of answers over time
            index = min(self.calls.count(host) - 1, len(answer) - 1)
            return list(answer[index])
        return list(answer)  # type: ignore[arg-type]


def make_fetcher(
    *,
    dns: FakeDNS | None = None,
    allow: list[Server] | None = None,
    ports: set[int] | None = None,
    ssl_context: ssl.SSLContext | None = None,
    max_concurrency: int = 4,
    **limits: Any,
) -> SafeFetcher:
    endpoints = frozenset(("127.0.0.1", s.port) for s in (allow or []))
    policy = AddressPolicy(
        allowed_ports=frozenset(ports or {80, 443, 8080, 8443}),
        test_allowed_endpoints=endpoints,
    )
    base_limits: dict[str, Any] = {"total_timeout_seconds": 5.0, "connect_timeout_seconds": 2.0}
    base_limits.update(limits)
    return SafeFetcher(
        FetchLimits(**base_limits),
        policy,
        resolve=dns or FakeDNS(),
        ssl_context=ssl_context,
        max_concurrency=max_concurrency,
    )


async def expect_error(fetcher: SafeFetcher, url: str, code: str) -> FetchError:
    with pytest.raises(FetchError) as info:
        await fetcher.fetch(url)
    assert info.value.code == code, f"{info.value.code}: {info.value.message}"
    return info.value


@pytest.fixture
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail the test if the fetcher tries to open any HTTP connection."""

    def forbidden(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("A network connection was attempted")

    monkeypatch.setattr(aiohttp, "ClientSession", forbidden)


# --- happy path ---------------------------------------------------------------


async def test_fetches_allowed_page_and_sends_only_safe_headers(public: Server) -> None:
    dns = FakeDNS({"site.test": ["127.0.0.1"]})
    fetcher = make_fetcher(dns=dns, allow=[public])
    result = await fetcher.fetch(public.url("/page?x=1", host="site.test"))

    assert result.status_code == 200
    assert result.content_type == "text/html"
    assert b"Hello" in result.body
    assert result.final_url == f"http://site.test:{public.port}/page?x=1"
    request = public.hits[0]
    # Host header carries the original hostname, though we connected to a pinned IP.
    assert request.headers["Host"] == f"site.test:{public.port}"
    assert request.headers["User-Agent"] == USER_AGENT
    assert "Cookie" not in request.headers
    assert "Authorization" not in request.headers


# --- blocked destinations: literals and hostnames ----------------------------------


@pytest.mark.parametrize(
    "host",
    ["localhost", "127.0.0.1", "[::1]", "127.0.0.2", "[::ffff:127.0.0.1]", "[::]", "0.0.0.0"],  # noqa: S104
)
async def test_loopback_targets_are_never_contacted(victim: Server, host: str) -> None:
    # The victim's port is allowed, so only the address check stands in the way.
    fetcher = make_fetcher(ports={victim.port})
    await expect_error(fetcher, f"http://{host}:{victim.port}/", "blocked_destination")
    assert victim.hits == []


@pytest.mark.parametrize(
    "host",
    [
        "10.0.0.1",
        "172.16.5.4",
        "192.168.1.1",
        "169.254.169.254",
        "100.64.0.1",
        "[fe80::1]",
        "[fc00::1]",
        "[fd00:ec2::254]",
        "[::ffff:10.0.0.1]",
        "[::ffff:169.254.169.254]",
        "[2002:a00:1::]",
        "[64:ff9b::a00:1]",
        "240.0.0.1",
        "255.255.255.255",
        "224.0.0.1",
        "[ff02::1]",
        "192.0.2.10",
    ],
)
async def test_private_reserved_and_mapped_literals_are_blocked(
    no_network: None, host: str
) -> None:
    await expect_error(make_fetcher(), f"http://{host}/", "blocked_destination")


@pytest.mark.parametrize("answer", [["10.0.0.5"], ["169.254.169.254"], ["::1"], ["fd00::5"]])
async def test_hostname_resolving_to_private_address_is_blocked(
    no_network: None, answer: list[str]
) -> None:
    dns = FakeDNS({"evil.test": answer})
    await expect_error(make_fetcher(dns=dns), "http://evil.test/", "blocked_destination")


async def test_hostname_resolving_to_loopback_victim_is_never_contacted(victim: Server) -> None:
    dns = FakeDNS({"evil.test": ["127.0.0.1"]})
    fetcher = make_fetcher(dns=dns, ports={victim.port})
    await expect_error(fetcher, f"http://evil.test:{victim.port}/", "blocked_destination")
    assert victim.hits == []


@pytest.mark.parametrize(
    "answer",
    [["93.184.215.14", "10.0.0.5"], ["10.0.0.5", "93.184.215.14"], ["2606:4700::1", "::1"]],
)
async def test_mixed_public_and_private_answers_are_blocked(
    no_network: None, answer: list[str]
) -> None:
    dns = FakeDNS({"mixed.test": answer})
    await expect_error(make_fetcher(dns=dns), "http://mixed.test/", "blocked_destination")


async def test_real_system_resolver_blocks_localhost_name(victim: Server) -> None:
    # Uses the operating system resolver (hosts file), not the fake one.
    # "localhost" is refused by name; "localhost.localhost-test.example" style
    # names are covered by the fake-DNS tests above.
    fetcher = SafeFetcher(
        FetchLimits(total_timeout_seconds=5),
        AddressPolicy(allowed_ports=frozenset({victim.port})),
    )
    await expect_error(fetcher, f"http://localhost:{victim.port}/", "blocked_destination")
    assert victim.hits == []
    addresses = await system_resolve("localhost", victim.port)
    assert addresses and all(a in ("127.0.0.1", "::1") for a in addresses)


# --- DNS rebinding / pinning ---------------------------------------------------


async def test_dns_is_resolved_once_and_connection_is_pinned(
    public: Server, victim: Server
) -> None:
    # First answer: the allowed server. Any later answer: a private address.
    dns = FakeDNS({"rebind.test": [["127.0.0.1"], ["10.0.0.5"]]})
    fetcher = make_fetcher(dns=dns, allow=[public])
    result = await fetcher.fetch(public.url("/page", host="rebind.test"))

    assert result.status_code == 200
    # One lookup for one hop: aiohttp never resolved the name again.
    # ("rebind.test" does not exist in real DNS, so success also proves the
    # connection used our pinned answer, not the system resolver.)
    assert dns.calls == ["rebind.test"]
    assert len(public.hits) == 1
    assert victim.hits == []


async def test_pinned_resolver_refuses_other_hostnames() -> None:
    resolver = _PinnedResolver("site.test", ["93.184.215.14"])
    assert [r["host"] for r in await resolver.resolve("site.test", 443)] == ["93.184.215.14"]
    with pytest.raises(OSError):
        await resolver.resolve("other.test", 443)


async def test_unknown_hostname_is_a_dns_error(no_network: None) -> None:
    await expect_error(make_fetcher(), "http://does-not-exist.test/", "dns_error")


async def test_slow_dns_times_out(no_network: None) -> None:
    async def slow(host: str, port: int) -> list[str]:
        await asyncio.sleep(5)
        return ["93.184.215.14"]

    fetcher = SafeFetcher(
        FetchLimits(connect_timeout_seconds=0.2, total_timeout_seconds=5),
        AddressPolicy(),
        resolve=slow,
    )
    await expect_error(fetcher, "http://slow-dns.test/", "dns_timeout")


# --- redirects ----------------------------------------------------------------


def redirect_to(location: str, status: int = 302) -> Handler:
    async def handler(request: web.Request) -> web.Response:
        return web.Response(status=status, headers={"Location": location})

    return handler


async def test_redirect_to_private_ip_is_blocked(servers: Servers, victim: Server) -> None:
    origin = await servers.start({"/": redirect_to(f"http://127.0.0.1:{victim.port}/secret")})
    fetcher = make_fetcher(allow=[origin], ports={victim.port})
    await expect_error(fetcher, origin.url("/"), "blocked_destination")
    assert len(origin.hits) == 1
    assert victim.hits == []


@pytest.mark.parametrize(
    "location",
    [
        "http://localhost:{port}/",
        "http://evil.test:{port}/",  # resolves to 127.0.0.1
        "http://[::ffff:127.0.0.1]:{port}/",
        "http://169.254.169.254/latest/meta-data/",
        "//127.0.0.1:{port}/",  # scheme-relative
    ],
)
async def test_redirects_to_internal_destinations_are_blocked(
    servers: Servers, victim: Server, location: str
) -> None:
    origin = await servers.start({"/": redirect_to(location.format(port=victim.port))})
    dns = FakeDNS({"evil.test": ["127.0.0.1"]})
    fetcher = make_fetcher(dns=dns, allow=[origin], ports={victim.port, 80})
    await expect_error(fetcher, origin.url("/"), "blocked_destination")
    assert victim.hits == []


@pytest.mark.parametrize(
    "location",
    ["file:///etc/passwd", "ftp://example.com/x", "javascript:alert(1)", "gopher://x.test/"],
)
async def test_redirects_to_unsupported_schemes_are_rejected(
    servers: Servers, location: str
) -> None:
    origin = await servers.start({"/": redirect_to(location)})
    await expect_error(make_fetcher(allow=[origin]), origin.url("/"), "invalid_redirect")


async def test_redirect_without_location_is_rejected(servers: Servers) -> None:
    async def handler(request: web.Request) -> web.Response:
        return web.Response(status=302)

    origin = await servers.start({"/": handler})
    await expect_error(make_fetcher(allow=[origin]), origin.url("/"), "invalid_redirect")


async def test_redirect_chain_limit(servers: Servers) -> None:
    async def hop(request: web.Request) -> web.Response:
        n = int(request.match_info["n"])
        if n == 0:
            return await html(request)
        return web.Response(status=301, headers={"Location": f"/hop/{n - 1}"})

    origin = await servers.start({"/hop/{n}": hop})
    fetcher = make_fetcher(allow=[origin], max_redirects=3)

    ok = await fetcher.fetch(origin.url("/hop/3"))  # exactly 3 redirects: allowed
    assert ok.redirect_count == 3
    assert ok.final_url.endswith("/hop/0")

    await expect_error(fetcher, origin.url("/hop/4"), "too_many_redirects")


async def test_redirect_loop_is_stopped(servers: Servers) -> None:
    origin = await servers.start({"/loop": redirect_to("/loop", 307)})
    fetcher = make_fetcher(allow=[origin], max_redirects=5)
    await expect_error(fetcher, origin.url("/loop"), "too_many_redirects")
    assert len(origin.hits) == 6  # original request + 5 redirects, then stop


async def test_redirect_across_allowed_hosts_is_followed_and_revalidated(
    servers: Servers, public: Server
) -> None:
    origin = await servers.start({"/": redirect_to(public.url("/page", host="next.test"))})
    dns = FakeDNS({"start.test": ["127.0.0.1"], "next.test": ["127.0.0.1"]})
    fetcher = make_fetcher(dns=dns, allow=[origin, public])
    result = await fetcher.fetch(origin.url("/", host="start.test"))
    assert result.final_url == public.url("/page", host="next.test")
    assert dns.calls == ["start.test", "next.test"]  # each hop resolved and checked


async def test_cookies_are_not_stored_or_forwarded(servers: Servers) -> None:
    seen: dict[str, str | None] = {}

    async def set_cookie(request: web.Request) -> web.Response:
        response = web.Response(status=302, headers={"Location": "/echo"})
        response.set_cookie("session", "abc")
        return response

    async def echo(request: web.Request) -> web.Response:
        seen["cookie"] = request.headers.get("Cookie")
        return await html(request)

    origin = await servers.start({"/": set_cookie, "/echo": echo})
    await make_fetcher(allow=[origin]).fetch(origin.url("/"))
    assert seen == {"cookie": None}


# --- size limits --------------------------------------------------------------


async def test_declared_oversized_response_is_rejected(servers: Servers) -> None:
    async def big(request: web.Request) -> web.Response:
        return web.Response(body=b"x" * 50_000, content_type="text/html")

    origin = await servers.start({"/": big})
    fetcher = make_fetcher(allow=[origin], max_response_bytes=10_000)
    await expect_error(fetcher, origin.url("/"), "response_too_large")


async def test_streamed_oversized_response_is_cut_off(servers: Servers) -> None:
    sent: dict[str, int] = {"bytes": 0}

    async def endless(request: web.Request) -> web.StreamResponse:
        response = web.StreamResponse(headers={"Content-Type": "text/html"})
        response.enable_chunked_encoding()  # no Content-Length
        await response.prepare(request)
        try:
            for _ in range(10_000):  # up to ~640 MB if nobody stops reading
                await response.write(b"x" * 65_536)
                sent["bytes"] += 65_536
        except ConnectionResetError, ConnectionError:
            pass
        return response

    origin = await servers.start({"/": endless})
    fetcher = make_fetcher(allow=[origin], max_response_bytes=200_000)
    await expect_error(fetcher, origin.url("/"), "response_too_large")
    # The fetcher stopped early instead of reading the whole stream.
    assert sent["bytes"] < 50 * 1024 * 1024


async def test_gzip_bomb_is_stopped_at_the_limit(servers: Servers) -> None:
    bomb = gzip.compress(b"\0" * (20 * 1024 * 1024))  # 20 MiB -> ~20 KiB compressed
    assert len(bomb) < 100_000

    async def handler(request: web.Request) -> web.Response:
        return web.Response(
            body=bomb, headers={"Content-Type": "text/html", "Content-Encoding": "gzip"}
        )

    origin = await servers.start({"/": handler})
    fetcher = make_fetcher(allow=[origin], max_response_bytes=1024 * 1024)
    await expect_error(fetcher, origin.url("/"), "response_too_large")


@pytest.mark.parametrize(
    ("encoding", "compress"),
    [
        ("gzip", gzip.compress),
        ("deflate", zlib.compress),
        ("deflate", lambda data: zlib.compress(data, wbits=-zlib.MAX_WBITS)),  # raw deflate
    ],
)
async def test_compressed_responses_are_decoded(
    servers: Servers, encoding: str, compress: Callable[[bytes], bytes]
) -> None:
    page = b"<html><body>" + b"Compressed page. " * 500 + b"</body></html>"

    async def handler(request: web.Request) -> web.Response:
        return web.Response(
            body=compress(page),
            headers={"Content-Type": "text/html; charset=utf-8", "Content-Encoding": encoding},
        )

    origin = await servers.start({"/": handler})
    result = await make_fetcher(allow=[origin]).fetch(origin.url("/"))
    assert result.body == page
    assert result.charset == "utf-8"
    assert result.response_bytes < len(page)


async def test_corrupt_compressed_data_is_rejected(servers: Servers) -> None:
    async def handler(request: web.Request) -> web.Response:
        return web.Response(
            body=b"this is not gzip at all",
            headers={"Content-Type": "text/html", "Content-Encoding": "gzip"},
        )

    origin = await servers.start({"/": handler})
    await expect_error(make_fetcher(allow=[origin]), origin.url("/"), "bad_response")


async def test_unsupported_compression_is_rejected(servers: Servers) -> None:
    async def handler(request: web.Request) -> web.Response:
        return web.Response(
            body=b"???", headers={"Content-Type": "text/html", "Content-Encoding": "br"}
        )

    origin = await servers.start({"/": handler})
    await expect_error(make_fetcher(allow=[origin]), origin.url("/"), "unsupported_encoding")


# --- timeouts -----------------------------------------------------------------


async def test_slow_response_times_out(servers: Servers) -> None:
    async def slow(request: web.Request) -> web.Response:
        await asyncio.sleep(3)
        return await html(request)

    origin = await servers.start({"/": slow})
    fetcher = make_fetcher(allow=[origin], total_timeout_seconds=0.5)
    await expect_error(fetcher, origin.url("/"), "timeout")


async def test_slowly_trickling_body_hits_total_timeout(servers: Servers) -> None:
    async def trickle(request: web.Request) -> web.StreamResponse:
        response = web.StreamResponse(headers={"Content-Type": "text/html"})
        await response.prepare(request)
        try:
            for _ in range(50):
                await response.write(b"x")  # one byte at a time, never idle long
                await asyncio.sleep(0.1)
        except ConnectionResetError, ConnectionError:
            pass
        return response

    origin = await servers.start({"/": trickle})
    fetcher = make_fetcher(allow=[origin], total_timeout_seconds=0.6)
    await expect_error(fetcher, origin.url("/"), "timeout")


# --- URL and port validation ----------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "",
        "not a url",
        "ftp://example.com/",
        "http://",
        "http://user:pw@example.com/",
        "http://exa mple.com/",
    ],
)
async def test_malformed_urls_are_rejected(no_network: None, url: str) -> None:
    await expect_error(make_fetcher(), url, "invalid_url")


@pytest.mark.parametrize("port", [22, 25, 3306, 6379, 9200, 65535])
async def test_unusual_ports_are_blocked(no_network: None, port: int) -> None:
    dns = FakeDNS({"example.test": ["93.184.215.14"]})
    error = await expect_error(
        make_fetcher(dns=dns), f"http://example.test:{port}/", "blocked_destination"
    )
    assert f"Port {port}" in error.message


@pytest.mark.parametrize("host", ["intranet", "printer.local", "db.internal"])
async def test_local_hostnames_are_blocked_before_dns(no_network: None, host: str) -> None:
    dns = FakeDNS({host: ["93.184.215.14"]})
    await expect_error(make_fetcher(dns=dns), f"http://{host}/", "blocked_destination")
    assert dns.calls == []


# --- responses ----------------------------------------------------------------


async def test_http_error_status_is_reported(servers: Servers) -> None:
    async def missing(request: web.Request) -> web.Response:
        return web.Response(status=404, text="nope")

    origin = await servers.start({"/": missing})
    error = await expect_error(make_fetcher(allow=[origin]), origin.url("/"), "http_error")
    assert error.http_status == 404


@pytest.mark.parametrize("content_type", ["application/pdf", "image/png", "application/json"])
async def test_non_html_content_is_rejected(servers: Servers, content_type: str) -> None:
    async def handler(request: web.Request) -> web.Response:
        return web.Response(body=b"%PDF-1.7", content_type=content_type)

    origin = await servers.start({"/": handler})
    await expect_error(make_fetcher(allow=[origin]), origin.url("/"), "unsupported_content_type")


# --- JSON (V2): same fetcher, other content types ----------------------------------


def serving(content_type: str, body: bytes = b'{"version": "1.2"}') -> Handler:
    async def handler(request: web.Request) -> web.StreamResponse:
        response = web.StreamResponse(headers={"Content-Type": content_type})
        response.content_length = len(body)
        await response.prepare(request)
        await response.write(body)
        return response

    return handler


@pytest.mark.parametrize(
    "content_type",
    [
        "application/json",
        "application/json; charset=utf-8",
        "Application/JSON",
        "application/ld+json",
        "application/vnd.github+json",
        "application/problem+json",
    ],
)
async def test_json_content_types_are_accepted_for_json(
    servers: Servers, content_type: str
) -> None:
    origin = await servers.start({"/": serving(content_type)})
    result = await make_fetcher(allow=[origin]).fetch(origin.url("/"), accept="json")
    assert result.body == b'{"version": "1.2"}'
    assert result.content_type == content_type.split(";")[0].lower()


@pytest.mark.parametrize(
    "content_type",
    [
        "text/html",
        "application/xhtml+xml",
        "text/plain",
        "text/json",
        "application/javascript",
        "application/jsonp",
        "application/json-seq",
        "application/x-json-stream",
        "application/+json",
        "application/pdf",
    ],
)
async def test_other_content_types_are_rejected_for_json(
    servers: Servers, content_type: str
) -> None:
    origin = await servers.start({"/": serving(content_type)})
    with pytest.raises(FetchError) as info:
        await make_fetcher(allow=[origin]).fetch(origin.url("/"), accept="json")
    assert info.value.code == "unsupported_content_type"
    if content_type in ("text/html", "application/xhtml+xml"):
        assert "returned an HTML page" in info.value.message
    else:
        assert "Only JSON can be monitored" in info.value.message


async def test_json_is_rejected_for_html_with_a_hint(servers: Servers) -> None:
    origin = await servers.start({"/": serving("application/vnd.api+json")})
    error = await expect_error(
        make_fetcher(allow=[origin]), origin.url("/"), "unsupported_content_type"
    )
    assert "returned JSON" in error.message and "Whole JSON" in error.message


@pytest.fixture
async def without_content_type() -> AsyncIterator[Server]:
    """A raw HTTP server: aiohttp's own server always adds a Content-Type."""
    body = b'{"version": "1.2"}'

    async def answer(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readuntil(b"\r\n\r\n")
        writer.write(
            b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\nConnection: close\r\n\r\n%s"
            % (len(body), body)
        )
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(answer, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    yield Server(port=port, base=f"http://127.0.0.1:{port}")
    server.close()
    await server.wait_closed()


@pytest.mark.parametrize("accept", ["html", "json"])
async def test_missing_content_type_is_allowed(
    without_content_type: Server, accept: Accept
) -> None:
    # As in V1: the parser then decides (invalid JSON fails as invalid_json).
    origin = without_content_type
    result = await make_fetcher(allow=[origin]).fetch(origin.url("/"), accept=accept)
    assert result.content_type is None
    assert result.body == b'{"version": "1.2"}'


@pytest.mark.parametrize(
    ("accept", "header"),
    [
        (None, "text/html,application/xhtml+xml;q=0.9,*/*;q=0.1"),
        ("html", "text/html,application/xhtml+xml;q=0.9,*/*;q=0.1"),
        ("json", "application/json,application/*+json;q=0.9"),
    ],
)
async def test_accept_header_matches_what_is_monitored(
    servers: Servers, accept: Accept | None, header: str
) -> None:
    origin = await servers.start({"/": serving("application/json"), "/page": html})
    fetcher = make_fetcher(allow=[origin])
    path = "/" if accept == "json" else "/page"
    if accept is None:
        await fetcher.fetch(origin.url(path))
    else:
        await fetcher.fetch(origin.url(path), accept=accept)
    assert origin.hits[0].headers["Accept"] == header


async def test_json_redirects_get_every_check_again(servers: Servers, victim: Server) -> None:
    # The JSON path is the same code: a redirect to an internal address is blocked.
    origin = await servers.start({"/": redirect_to(victim.url("/api"))})
    with pytest.raises(FetchError) as info:
        await make_fetcher(allow=[origin]).fetch(origin.url("/"), accept="json")
    assert info.value.code == "blocked_destination"
    assert victim.hits == []


# --- TLS ----------------------------------------------------------------------


@pytest.fixture(scope="module")
def ca() -> trustme.CA:
    return trustme.CA()


def server_tls(ca: trustme.CA, hostname: str) -> ssl.SSLContext:
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    ca.issue_cert(hostname).configure_cert(context)
    return context


def client_tls_trusting(ca: trustme.CA) -> ssl.SSLContext:
    context = ssl.create_default_context()
    ca.configure_trust(context)
    return context


async def test_default_tls_context_verifies_certificates() -> None:
    fetcher = make_fetcher()
    context = fetcher._ssl_context
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname is True


async def test_untrusted_certificate_is_rejected(servers: Servers, ca: trustme.CA) -> None:
    origin = await servers.start({"/": html}, ssl_context=server_tls(ca, "secure.test"))
    dns = FakeDNS({"secure.test": ["127.0.0.1"]})
    fetcher = make_fetcher(dns=dns, allow=[origin])  # default trust store: CA unknown
    await expect_error(fetcher, origin.url("/", host="secure.test"), "tls_error")


async def test_trusted_certificate_with_pinned_ip_verifies_hostname(
    servers: Servers, ca: trustme.CA
) -> None:
    origin = await servers.start({"/": html}, ssl_context=server_tls(ca, "secure.test"))
    dns = FakeDNS({"secure.test": ["127.0.0.1"]})
    fetcher = make_fetcher(dns=dns, allow=[origin], ssl_context=client_tls_trusting(ca))
    result = await fetcher.fetch(origin.url("/", host="secure.test"))
    assert result.status_code == 200
    assert origin.hits[0].headers["Host"] == f"secure.test:{origin.port}"


async def test_certificate_for_another_hostname_is_rejected(
    servers: Servers, ca: trustme.CA
) -> None:
    origin = await servers.start({"/": html}, ssl_context=server_tls(ca, "other.test"))
    dns = FakeDNS({"secure.test": ["127.0.0.1"]})
    fetcher = make_fetcher(dns=dns, allow=[origin], ssl_context=client_tls_trusting(ca))
    await expect_error(fetcher, origin.url("/", host="secure.test"), "tls_error")


# --- environment, concurrency, logging --------------------------------------------


async def test_proxy_environment_variables_are_ignored(
    monkeypatch: pytest.MonkeyPatch, public: Server, victim: Server
) -> None:
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY"):
        monkeypatch.setenv(name, victim.base)
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    result = await make_fetcher(allow=[public]).fetch(public.url("/"))
    assert result.status_code == 200
    assert victim.hits == []


async def test_global_concurrency_limit(servers: Servers) -> None:
    state = {"active": 0, "peak": 0}

    async def handler(request: web.Request) -> web.Response:
        state["active"] += 1
        state["peak"] = max(state["peak"], state["active"])
        await asyncio.sleep(0.15)
        state["active"] -= 1
        return await html(request)

    origin = await servers.start({"/": handler})
    fetcher = make_fetcher(allow=[origin], max_concurrency=2)
    await asyncio.gather(*(fetcher.fetch(origin.url("/")) for _ in range(6)))
    assert state["peak"] == 2


async def test_logs_do_not_contain_query_strings(
    public: Server, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="app.services.safe_fetcher")
    await make_fetcher(allow=[public]).fetch(public.url("/page?token=s3cret-value"))
    assert "s3cret-value" not in caplog.text
    assert "/page?<redacted>" in caplog.text


async def test_gzip_bomb_never_inflates_beyond_the_limit_in_memory(servers: Servers) -> None:
    import tracemalloc

    bomb = gzip.compress(b"\0" * (50 * 1024 * 1024))  # 50 MiB when inflated

    async def handler(request: web.Request) -> web.Response:
        return web.Response(
            body=bomb, headers={"Content-Type": "text/html", "Content-Encoding": "gzip"}
        )

    origin = await servers.start({"/": handler})
    fetcher = make_fetcher(allow=[origin], max_response_bytes=1024 * 1024)
    tracemalloc.start()
    try:
        await expect_error(fetcher, origin.url("/"), "response_too_large")
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    # Peak Python memory stays a small multiple of the 1 MiB limit, nowhere
    # near the 50 MiB the bomb would inflate to.
    assert peak < 8 * 1024 * 1024, f"peak {peak / 1024 / 1024:.1f} MiB"


async def test_wire_bytes_are_capped_even_when_they_decompress_to_nothing(
    servers: Servers,
) -> None:
    # A tiny valid gzip page followed by megabytes of trailing data. The
    # decompressor produces no more output, so only the wire-byte cap stops it.
    payload = gzip.compress(b"<html>hi</html>") + b"\0" * (5 * 1024 * 1024)

    async def handler(request: web.Request) -> web.StreamResponse:
        response = web.StreamResponse(
            headers={"Content-Type": "text/html", "Content-Encoding": "gzip"}
        )
        response.enable_chunked_encoding()  # no Content-Length to pre-check
        await response.prepare(request)
        try:
            for start in range(0, len(payload), 65_536):
                await response.write(payload[start : start + 65_536])
        except ConnectionResetError, ConnectionError:
            pass
        return response

    origin = await servers.start({"/": handler})
    fetcher = make_fetcher(allow=[origin], max_response_bytes=1024 * 1024)
    await expect_error(fetcher, origin.url("/"), "response_too_large")


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("http://example.com/a?token=x", "http://example.com/a?<redacted>"),
        ("http://alice:hunter2@example.com/a", "http://example.com/a"),
        ("https://u@example.com:8443/", "https://example.com:8443/"),
        ("http://[not-an-ip/x", "<invalid URL>"),
        ("", "<invalid URL>"),
    ],
)
def test_redact_url_hides_secrets_and_never_raises(url: str, expected: str) -> None:
    from app.services.safe_fetcher import redact_url

    assert redact_url(url) == expected


@pytest.mark.parametrize("url", ["http://[not-an-ip/x", "http://[::1/", "http://exa\x00mple.com/"])
async def test_malformed_urls_raise_fetch_error_not_crash(no_network: None, url: str) -> None:
    await expect_error(make_fetcher(), url, "invalid_url")


async def test_credentials_in_url_never_reach_the_logs(
    no_network: None, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="app.services.safe_fetcher")
    await expect_error(make_fetcher(), "http://alice:hunter2@example.com/", "invalid_url")
    assert "hunter2" not in caplog.text
    assert caplog.text.isascii()


@pytest.mark.parametrize(
    "location",
    [
        "http://[bad/",
        "http://[::1",
        "https://exa mple.com/",
        "http://example.com:99999/",
        "http://example.com:abc/",
        "http://user:pw@example.com/",
        "http:///nohost",
        "\\\\evil.test\\share",
        "http://" + "a" * 5000 + ".com/",
        "%%%",
        "http://%00/",
    ],
)
async def test_hostile_redirect_targets_fail_cleanly(servers: Servers, location: str) -> None:
    async def handler(request: web.Request) -> web.Response:
        response = web.Response(status=302)
        response.headers["Location"] = location
        return response

    origin = await servers.start({"/": handler})
    with pytest.raises(FetchError) as info:
        await make_fetcher(allow=[origin]).fetch(origin.url("/"))
    # Relative targets like "%%%" are valid and lead back to the same server,
    # which answers 404: also a clean, expected failure.
    assert info.value.code in {"invalid_redirect", "blocked_destination", "dns_error", "http_error"}


async def test_resolver_unicode_error_is_a_dns_error(no_network: None) -> None:
    async def broken(host: str, port: int) -> list[str]:
        raise UnicodeError("label too long")

    fetcher = SafeFetcher(FetchLimits(), AddressPolicy(), resolve=broken)
    await expect_error(fetcher, "http://example.test/", "dns_error")


async def test_unexpected_errors_become_fetch_errors_and_are_logged(
    no_network: None, caplog: pytest.LogCaptureFixture
) -> None:
    async def buggy(host: str, port: int) -> list[str]:
        raise RuntimeError("internal detail that users must not see")

    fetcher = SafeFetcher(FetchLimits(), AddressPolicy(), resolve=buggy)
    error = await expect_error(fetcher, "http://example.test/", "internal_error")
    assert "internal detail" not in error.message
    assert "internal detail" in caplog.text


async def test_cancellation_is_not_swallowed(servers: Servers) -> None:
    async def slow(request: web.Request) -> web.Response:
        await asyncio.sleep(5)
        return await html(request)

    origin = await servers.start({"/": slow})
    task = asyncio.create_task(make_fetcher(allow=[origin]).fetch(origin.url("/")))
    await asyncio.sleep(0.2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


def test_default_tls_context_uses_certifi_roots() -> None:
    import certifi

    context = make_fetcher()._ssl_context
    # certifi's bundle has well over 100 root certificates.
    assert context.cert_store_stats()["x509_ca"] > 100
    assert certifi.where()
