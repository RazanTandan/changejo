"""Safe HTTP(S) fetcher: the only code that contacts monitored websites.

For every request *and every redirect hop*:

1. Validate the URL's syntax (app/services/url_policy.py) and hostname.
2. Resolve the hostname ONCE and check EVERY returned address against the
   address policy. If any address is private/local/reserved, refuse.
3. Pin the connection to exactly those checked addresses (a custom aiohttp
   resolver that returns only them), so a second, different DNS answer
   ("DNS rebinding") can never be used. TLS still verifies the certificate
   against the original hostname (SNI), so HTTPS security is unchanged.
4. Never follow redirects automatically; validate each Location from step 1.

Limits: total time for the whole redirect chain, connect/DNS time, redirect
count, bytes on the wire, and bytes after decompression (we decompress
ourselves with a hard cap, so a small gzip "bomb" cannot exhaust memory).

No cookies, credentials, proxies (HTTP_PROXY etc. are ignored), or
caller-supplied headers are ever sent.

HTML pages and JSON documents (V2) go through this same code; ``accept``
only changes the Accept header and which content types are allowed.

Reliability (V2):
- Conditional requests: ``validators`` (ETag / Last-Modified from an earlier
  response) are sent only to the exact URL that sent them, never to another
  URL after a redirect. A 304 then becomes a result marked ``not_modified``;
  without validators sent, a 304 is still an ``http_error``. Validators from
  responses are stored only when well-formed.
- ``Retry-After`` on 429/503 (seconds or an HTTP date) is reported as
  ``FetchError.retry_after_seconds``, clamped to ``MAX_RETRY_AFTER_SECONDS``,
  so a server can never push work back indefinitely.
- Per-host pacing (``host_pacing.py``): one request per host at a time, with a
  pause between fetches. Waiting for a turn does not use up the time limit.
"""

import asyncio
import functools
import ipaddress
import logging
import math
import re
import socket
import ssl
import time
import zlib
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Literal
from urllib.parse import urljoin, urlsplit, urlunsplit

import aiohttp
import certifi
from aiohttp.abc import AbstractResolver, ResolveResult

from app.core.config import Settings
from app.services.address_policy import AddressPolicy, BlockedDestinationError
from app.services.host_pacing import HostPacer
from app.services.url_policy import InvalidUrlError, ParsedUrl, normalize_url

logger = logging.getLogger(__name__)

USER_AGENT = "WebpageChangeMonitor/0.1 (self-hosted page change monitor)"
REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
HTML_CONTENT_TYPES = frozenset({"text/html", "application/xhtml+xml"})
# JSON: application/json and the structured-syntax "+json" types (RFC 6839),
# e.g. application/ld+json or application/vnd.github+json.
_JSON_CONTENT_TYPE = re.compile(r"application/(?:json|[a-z0-9!#$&^_.+-]+\+json)")
ACCEPT_HEADERS = {
    "html": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.1",
    "json": "application/json,application/*+json;q=0.9",
}

# What the caller can process. Only the response handling differs: every
# address, redirect, TLS and size check is the same for both.
type Accept = Literal["html", "json"]
_READ_CHUNK_BYTES = 64 * 1024

# Retry-After is read on these statuses only, and never trusted beyond an hour.
RETRY_AFTER_STATUSES = frozenset({429, 503})
MAX_RETRY_AFTER_SECONDS = 3600
_RETRY_AFTER_SECONDS = re.compile(r"[0-9]{1,10}")
# Validators are stored and sent back only in their standard forms (RFC 9110):
# an ETag is a quoted string of visible ASCII, optionally weak (W/"...").
_ETAG = re.compile(r'(?:W/)?"[\x21\x23-\x7e]*"')
_MAX_ETAG_LENGTH = 200
_MAX_DATE_LENGTH = 64

type Resolve = Callable[[str, int], Awaitable[list[str]]]


class FetchError(Exception):
    """A fetch failed. ``code`` is stable for programs; ``message`` is safe to show users."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        http_status: int | None = None,
        retry_after_seconds: int | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status
        # The delay the server asked for (Retry-After on 429/503), already clamped.
        self.retry_after_seconds = retry_after_seconds


@dataclass(frozen=True)
class Validators:
    """ETag / Last-Modified that ``url`` sent with an earlier response."""

    url: str  # they are sent to this exact URL only
    etag: str | None = None
    last_modified: str | None = None


@dataclass(frozen=True)
class FetchLimits:
    connect_timeout_seconds: float = 10.0
    total_timeout_seconds: float = 30.0
    max_redirects: int = 5
    max_response_bytes: int = 5 * 1024 * 1024
    max_url_length: int = 2048

    @classmethod
    def from_settings(cls, settings: Settings) -> FetchLimits:
        return cls(
            connect_timeout_seconds=settings.fetch_connect_timeout_seconds,
            total_timeout_seconds=settings.fetch_total_timeout_seconds,
            max_redirects=settings.fetch_max_redirects,
            max_response_bytes=settings.fetch_max_response_bytes,
            max_url_length=settings.max_url_length,
        )


@dataclass(frozen=True)
class FetchResult:
    requested_url: str
    final_url: str  # after validated redirects
    status_code: int
    content_type: str | None  # e.g. "text/html" (no parameters)
    charset: str | None  # from the Content-Type header, if any
    body: bytes  # decompressed
    response_bytes: int  # bytes received on the wire
    redirect_count: int
    duration_ms: int
    # 304 to a conditional request: nothing changed, and ``body`` is empty.
    not_modified: bool = False
    # Validators the response sent (well-formed ones only), for the next fetch.
    etag: str | None = None
    last_modified: str | None = None


@dataclass(frozen=True)
class _Response:
    status: int
    content_type: str | None
    charset: str | None
    body: bytes
    wire_bytes: int
    etag: str | None
    last_modified: str | None
    not_modified: bool = False


async def system_resolve(host: str, port: int) -> list[str]:
    """Resolve ``host`` with the operating system's resolver; return unique IPs."""
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
    addresses: list[str] = []
    for info in infos:
        address = str(info[4][0])
        if address not in addresses:
            addresses.append(address)
    return addresses


@functools.cache
def default_ssl_context() -> ssl.SSLContext:
    """TLS settings: certificate and hostname verification ON.

    Trusts Mozilla's root certificates (certifi). The Windows system store can
    lack roots that Windows only downloads on demand, which breaks real sites.
    Built once and shared (loading the roots is slow; contexts are reusable).
    """
    return ssl.create_default_context(cafile=certifi.where())


class _PinnedResolver(AbstractResolver):
    """aiohttp resolver that only ever returns the addresses we already checked."""

    def __init__(self, host: str, addresses: list[str]) -> None:
        self._host = host
        self._addresses = addresses

    async def resolve(
        self, host: str, port: int = 0, family: socket.AddressFamily = socket.AF_INET
    ) -> list[ResolveResult]:
        if host.rstrip(".").lower() != self._host:
            # Should never happen: one connector is used for one host only.
            raise OSError("Refusing to resolve an unexpected hostname")
        return [
            {
                "hostname": host,
                "host": address,
                "port": port,
                "family": socket.AF_INET6 if ":" in address else socket.AF_INET,
                "proto": 0,
                "flags": socket.AI_NUMERICHOST,
            }
            for address in self._addresses
        ]

    async def close(self) -> None:
        return None


def redact_url(url: str) -> str:
    """URL for logs. Never raises.

    Drops user:password@ and the query string (both may hold secrets) and keeps
    the output ASCII-safe. Unparseable input is logged as "<invalid URL>".
    """
    try:
        parts = urlsplit(url)
        host = parts.hostname
        port = parts.port
    except ValueError:
        return "<invalid URL>"
    if not parts.scheme or not host:
        return "<invalid URL>"
    netloc = f"[{host}]" if ":" in host else host
    if port is not None:
        netloc = f"{netloc}:{port}"
    query = "?<redacted>" if parts.query else ""
    path = parts.path.encode("ascii", "backslashreplace").decode("ascii")
    netloc = netloc.encode("ascii", "backslashreplace").decode("ascii")
    return urlunsplit((parts.scheme, netloc, path, "", "")) + query


class SafeFetcher:
    def __init__(
        self,
        limits: FetchLimits,
        policy: AddressPolicy,
        *,
        max_concurrency: int = 4,
        resolve: Resolve = system_resolve,
        ssl_context: ssl.SSLContext | None = None,
        host_spacing_seconds: float = 2.0,
    ) -> None:
        self._limits = limits
        self._policy = policy
        self._resolve = resolve
        self._ssl_context = ssl_context or default_ssl_context()
        self._semaphore = asyncio.Semaphore(max_concurrency)
        self._pacer = HostPacer(host_spacing_seconds)

    @classmethod
    def from_settings(cls, settings: Settings) -> SafeFetcher:
        return cls(
            FetchLimits.from_settings(settings),
            AddressPolicy(allowed_ports=frozenset(settings.fetch_allowed_ports)),
            max_concurrency=settings.max_concurrent_checks,
            host_spacing_seconds=settings.fetch_host_spacing_seconds,
        )

    async def fetch(
        self, url: str, *, accept: Accept = "html", validators: Validators | None = None
    ) -> FetchResult:
        """Fetch ``url`` safely. Raises ``FetchError`` on any failure.

        ``accept`` chooses the content types allowed (and the Accept header):
        HTML pages, or JSON documents. ``validators`` make the request
        conditional where their URL is requested (see the module docstring).
        """
        async with self._semaphore:  # global concurrency limit
            started = time.monotonic()
            budget = _TimeBudget(self._limits.total_timeout_seconds)
            try:
                result = await self._fetch_chain(url, started, accept, validators, budget)
            except FetchError as exc:
                logger.info("Fetch failed (%s) for %s", exc.code, redact_url(url))
                raise
            except TimeoutError as exc:
                logger.info("Fetch timed out for %s", redact_url(url))
                raise FetchError("timeout", "The website did not respond in time") from exc
            except Exception as exc:
                # Safety net: callers (e.g. the scheduler) always get a FetchError.
                # Details go to the server log only. Cancellation is a
                # BaseException and is deliberately not caught here.
                logger.exception("Unexpected error while fetching %s", redact_url(url))
                raise FetchError(
                    "internal_error", "An unexpected error occurred while fetching the page"
                ) from exc
            logger.info(
                "Fetched %s -> HTTP %s%s, %d bytes, %d redirect(s)",
                redact_url(url),
                result.status_code,
                " (not modified)" if result.not_modified else "",
                len(result.body),
                result.redirect_count,
            )
            return result

    # --- one hop at a time -------------------------------------------------

    async def _fetch_chain(
        self,
        url: str,
        started: float,
        accept: Accept,
        validators: Validators | None,
        budget: _TimeBudget,
    ) -> FetchResult:
        current = self._validate_url(url, is_redirect=False)
        requested_url = current.url
        redirects = 0
        this_fetch = object()  # tells the pacer which requests belong together
        while True:
            async with budget.spend():
                addresses = await self._resolve_and_check(current)
            # Never to another URL: validators belong to the URL that sent them.
            conditional = validators if validators and validators.url == current.url else None
            async with self._pacer.turn(current.host, this_fetch), budget.spend():
                outcome = await self._request(current, addresses, accept, conditional)
            if isinstance(outcome, str):  # a redirect Location
                if redirects >= self._limits.max_redirects:
                    raise FetchError(
                        "too_many_redirects",
                        f"The website redirected more than {self._limits.max_redirects} times",
                    )
                redirects += 1
                try:
                    next_url = urljoin(current.url, outcome)
                except ValueError as exc:  # e.g. "http://[bad/" from a hostile server
                    raise FetchError(
                        "invalid_redirect", "The website redirected to an invalid URL"
                    ) from exc
                current = self._validate_url(next_url, is_redirect=True)
                continue
            return FetchResult(
                requested_url=requested_url,
                final_url=current.url,
                status_code=outcome.status,
                content_type=outcome.content_type,
                charset=outcome.charset,
                body=outcome.body,
                response_bytes=outcome.wire_bytes,
                redirect_count=redirects,
                duration_ms=int((time.monotonic() - started) * 1000),
                not_modified=outcome.not_modified,
                etag=outcome.etag,
                last_modified=outcome.last_modified,
            )

    def _validate_url(self, url: str, *, is_redirect: bool) -> ParsedUrl:
        try:
            parsed = normalize_url(url, max_length=self._limits.max_url_length)
            self._policy.check_hostname(parsed.host)
        except InvalidUrlError as exc:
            if is_redirect:
                raise FetchError(
                    "invalid_redirect", f"The website redirected to an invalid URL: {exc}"
                ) from exc
            raise FetchError("invalid_url", str(exc)) from exc
        except BlockedDestinationError as exc:
            raise FetchError("blocked_destination", str(exc)) from exc
        return parsed

    async def _resolve_and_check(self, target: ParsedUrl) -> list[str]:
        if _is_ip(target.host):
            addresses = [target.host]
        else:
            try:
                async with asyncio.timeout(self._limits.connect_timeout_seconds):
                    addresses = await self._resolve(target.host, target.port)
            except TimeoutError as exc:
                raise FetchError(
                    "dns_timeout", "Looking up the website's address timed out"
                ) from exc
            except (OSError, ValueError) as exc:  # ValueError covers UnicodeError
                raise FetchError("dns_error", "The website's hostname could not be found") from exc
            if not addresses:
                raise FetchError("dns_error", "The website's hostname could not be found")

        # Every address must pass; one bad answer blocks the whole hostname.
        for address in addresses:
            try:
                self._policy.check_address(address, target.port)
            except ValueError as exc:  # resolver returned something that isn't an IP
                raise FetchError("dns_error", "The website's hostname could not be found") from exc
            except BlockedDestinationError as exc:
                raise FetchError("blocked_destination", str(exc)) from exc
        return addresses

    async def _request(
        self,
        target: ParsedUrl,
        addresses: list[str],
        accept: Accept,
        conditional: Validators | None,
    ) -> str | _Response:
        connector = aiohttp.TCPConnector(
            resolver=_PinnedResolver(target.host, addresses),
            use_dns_cache=False,
            ssl=self._ssl_context,
            force_close=True,
            limit=1,
        )
        timeout = aiohttp.ClientTimeout(
            total=None,  # the whole chain is bounded in fetch()
            sock_connect=self._limits.connect_timeout_seconds,
            sock_read=self._limits.total_timeout_seconds,
        )
        headers = {
            "User-Agent": USER_AGENT,
            "Accept": ACCEPT_HEADERS[accept],
            "Accept-Encoding": "gzip, deflate",
        }
        sent_validators = False
        if conditional is not None:
            # Checked again before sending: only standard forms ever go out.
            if etag := _valid_etag(conditional.etag):
                headers["If-None-Match"] = etag
                sent_validators = True
            if date := _valid_date(conditional.last_modified):
                headers["If-Modified-Since"] = date
                sent_validators = True
        try:
            async with (
                aiohttp.ClientSession(
                    connector=connector,
                    timeout=timeout,
                    trust_env=False,  # ignore HTTP_PROXY/HTTPS_PROXY and .netrc
                    cookie_jar=aiohttp.DummyCookieJar(),  # never store or send cookies
                    auto_decompress=False,  # we decompress ourselves, with a size cap
                    headers=headers,
                ) as session,
                session.get(target.url, allow_redirects=False) as response,
            ):
                if response.status in REDIRECT_STATUSES:
                    location = response.headers.get("Location")
                    if not location:
                        raise FetchError(
                            "invalid_redirect", "The website sent a redirect without a target"
                        )
                    return location
                return await self._read_response(response, accept, sent_validators)
        except FetchError:
            raise
        except aiohttp.ClientConnectorCertificateError as exc:
            raise FetchError(
                "tls_error", "The website's TLS certificate could not be verified"
            ) from exc
        except aiohttp.ClientSSLError as exc:
            raise FetchError(
                "tls_error", "A secure (TLS) connection could not be established"
            ) from exc
        except aiohttp.ClientConnectorError as exc:
            raise FetchError("connect_error", "Could not connect to the website") from exc
        except (aiohttp.ServerTimeoutError, TimeoutError) as exc:
            raise FetchError("timeout", "The website did not respond in time") from exc
        except aiohttp.InvalidURL as exc:
            raise FetchError("invalid_url", "The URL could not be requested") from exc
        except aiohttp.ClientError as exc:
            raise FetchError(
                "bad_response", "The website sent an invalid or incomplete response"
            ) from exc

    async def _read_response(
        self, response: aiohttp.ClientResponse, accept: Accept, sent_validators: bool
    ) -> _Response:
        status = response.status
        etag = _valid_etag(response.headers.get("ETag"))
        last_modified = _valid_date(response.headers.get("Last-Modified"))
        if status == 304 and sent_validators:
            return _Response(304, None, None, b"", 0, etag, last_modified, not_modified=True)
        if not 200 <= status < 300:
            retry_after = None
            if status in RETRY_AFTER_STATUSES:
                retry_after = parse_retry_after(
                    response.headers.get("Retry-After"), now=datetime.now(UTC)
                )
            raise FetchError(
                "http_error",
                f"The website returned HTTP {status}",
                http_status=status,
                retry_after_seconds=retry_after,
            )

        raw_type = response.headers.get("Content-Type")
        content_type = raw_type.split(";", 1)[0].strip().lower() if raw_type else None
        # No Content-Type at all is allowed, as in V1: the parser then decides.
        if content_type and not _accepted(content_type, accept):
            raise FetchError(
                "unsupported_content_type",
                _unsupported_message(content_type[:100], accept),
                http_status=status,
            )

        limit = self._limits.max_response_bytes
        declared = response.headers.get("Content-Length")
        if declared and declared.isdigit() and int(declared) > limit:
            raise _too_large(limit, status)

        decoder = _BoundedDecoder(response.headers.get("Content-Encoding", ""), limit, status)
        wire_bytes = 0
        async for chunk in response.content.iter_chunked(_READ_CHUNK_BYTES):
            wire_bytes += len(chunk)
            if wire_bytes > limit:
                raise _too_large(limit, status)
            decoder.feed(chunk)
        body = decoder.finish()
        return _Response(
            status, content_type, response.charset, body, wire_bytes, etag, last_modified
        )


class _TimeBudget:
    """The total time limit of one fetch. Only work uses it up (DNS lookups and
    requests); waiting for a host's turn (pacing) does not."""

    def __init__(self, seconds: float) -> None:
        self._left = seconds

    @asynccontextmanager
    async def spend(self) -> AsyncIterator[None]:
        if self._left <= 0:
            raise TimeoutError
        began = time.monotonic()
        try:
            async with asyncio.timeout(self._left):
                yield
        finally:
            self._left -= time.monotonic() - began


def parse_retry_after(value: str | None, *, now: datetime) -> int | None:
    """Seconds to wait from a Retry-After header (delta-seconds or HTTP date),
    clamped to 0..MAX_RETRY_AFTER_SECONDS. None if missing or not understood."""
    if value is None:
        return None
    value = value.strip()
    if _RETRY_AFTER_SECONDS.fullmatch(value):
        return min(int(value), MAX_RETRY_AFTER_SECONDS)
    if len(value) > _MAX_DATE_LENGTH or not value.isascii():
        return None
    try:
        when = parsedate_to_datetime(value)
    except TypeError, ValueError, IndexError, OverflowError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)  # HTTP dates are always GMT
    seconds = math.ceil((when - now).total_seconds())
    return min(max(seconds, 0), MAX_RETRY_AFTER_SECONDS)


def _valid_etag(value: str | None) -> str | None:
    if value is None:
        return None
    value = value.strip()
    if len(value) <= _MAX_ETAG_LENGTH and _ETAG.fullmatch(value):
        return value
    return None


def _valid_date(value: str | None) -> str | None:
    if value is None:
        return None
    value = value.strip()
    if not value or len(value) > _MAX_DATE_LENGTH or not value.isascii():
        return None
    if not value.isprintable():
        return None
    try:
        parsedate_to_datetime(value)
    except TypeError, ValueError, IndexError, OverflowError:
        return None
    return value


def _accepted(content_type: str, accept: Accept) -> bool:
    if accept == "json":
        return _JSON_CONTENT_TYPE.fullmatch(content_type) is not None
    return content_type in HTML_CONTENT_TYPES


def _unsupported_message(content_type: str, accept: Accept) -> str:
    if accept == "json":
        if content_type in HTML_CONTENT_TYPES:
            return (
                f"This URL returned an HTML page ({content_type}), not JSON. "
                "To monitor a page, choose “Whole page” or a part of the page."
            )
        return f"Only JSON can be monitored with this setting (this URL returned {content_type})"
    if _JSON_CONTENT_TYPE.fullmatch(content_type):
        return (
            f"This URL returned JSON ({content_type}), not an HTML page. "
            "To monitor it, choose “Whole JSON” or “JSON values (JSONPath)”."
        )
    return f"Only HTML pages can be monitored (this URL returned {content_type})"


def _too_large(limit: int, status: int) -> FetchError:
    return FetchError(
        "response_too_large",
        f"The page is larger than the {limit // 1024} KiB limit",
        http_status=status,
    )


class _BoundedDecoder:
    """Collects the body, decompressing gzip/deflate without exceeding ``limit`` bytes."""

    def __init__(self, content_encoding: str, limit: int, status: int) -> None:
        encoding = content_encoding.strip().lower()
        self._limit = limit
        self._status = status
        self._output = bytearray()
        self._deflate_raw_fallback = False
        if encoding in ("", "identity"):
            self._decompressor: zlib._Decompress | None = None
        elif encoding in ("gzip", "x-gzip"):
            self._decompressor = zlib.decompressobj(16 + zlib.MAX_WBITS)
        elif encoding == "deflate":
            # Officially zlib-wrapped, but some servers send raw deflate.
            self._decompressor = zlib.decompressobj(zlib.MAX_WBITS)
            self._deflate_raw_fallback = True
        else:
            raise FetchError(
                "unsupported_encoding",
                "The website used an unsupported compression format",
                http_status=status,
            )
        self._first_chunk = True

    def feed(self, chunk: bytes) -> None:
        if self._decompressor is None:
            self._append(chunk)
            return
        remaining = self._limit - len(self._output)
        try:
            # max_length caps the output of this call: we never inflate more
            # than (remaining + 1) bytes, so a decompression bomb stops here.
            data = self._decompressor.decompress(chunk, remaining + 1)
        except zlib.error as exc:
            if self._first_chunk and self._deflate_raw_fallback:
                self._decompressor = zlib.decompressobj(-zlib.MAX_WBITS)
                self._deflate_raw_fallback = False
                self.feed(chunk)
                return
            raise FetchError(
                "bad_response", "The website sent corrupt compressed data", http_status=self._status
            ) from exc
        self._first_chunk = False
        self._append(data)
        if self._decompressor.unconsumed_tail:
            raise _too_large(self._limit, self._status)

    def finish(self) -> bytes:
        if self._decompressor is not None:
            try:
                self._append(self._decompressor.flush())
            except zlib.error as exc:
                raise FetchError(
                    "bad_response",
                    "The website sent corrupt compressed data",
                    http_status=self._status,
                ) from exc
            if not self._decompressor.eof and not self._first_chunk:
                raise FetchError(
                    "bad_response",
                    "The website sent incomplete compressed data",
                    http_status=self._status,
                )
        return bytes(self._output)

    def _append(self, data: bytes) -> None:
        if len(self._output) + len(data) > self._limit:
            raise _too_large(self._limit, self._status)
        self._output += data


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True
