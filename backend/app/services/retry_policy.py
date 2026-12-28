"""Which failed checks are retried, when, and how failures are described (V2).

Temporary failures (the website may well work in a minute): DNS lookup timed
out, could not connect, timed out, an invalid or incomplete response, and HTTP
429, 500, 502, 503, 504. Everything else is permanent and is not retried:
blocked or invalid URLs, TLS errors, other HTTP errors (e.g. 404), redirects
refused, too large, wrong content type, invalid JSON, invalid expressions,
no matches, ignore rules that removed everything, extraction limits,
internal errors. A permanent problem does not
go away by asking again; retrying it would only bother the website.

Schedule: at most ``MAX_RETRIES`` retries of one scheduled check, after about
1 and 5 minutes, each ±20 % (jitter, so monitors that failed together do not
all retry at the same moment). If the website asked for more time
(``Retry-After``, at most an hour; see safe_fetcher.py), the retry waits that
long. A retry is only scheduled if it comes before the monitor's next regular
check; otherwise the regular check simply takes its place. So retries never
add up to more than the monitor's own interval.
"""

from enum import StrEnum

RETRY_DELAYS_SECONDS = (60.0, 300.0)
MAX_RETRIES = len(RETRY_DELAYS_SECONDS)
JITTER = 0.2

TEMPORARY_ERROR_CODES = frozenset({"dns_timeout", "connect_error", "timeout", "bad_response"})
TEMPORARY_HTTP_STATUSES = frozenset({429, 500, 502, 503, 504})


def is_temporary(code: str, http_status: int | None) -> bool:
    if code == "http_error":
        return http_status in TEMPORARY_HTTP_STATUSES
    return code in TEMPORARY_ERROR_CODES


def retry_delay_seconds(retry: int, *, retry_after_seconds: int | None, jitter: float) -> float:
    """Delay before retry number ``retry`` (1-based). ``jitter`` is in -1..1."""
    jitter = min(max(jitter, -1.0), 1.0)
    delay = RETRY_DELAYS_SECONDS[retry - 1] * (1 + JITTER * jitter)
    if retry_after_seconds is not None:
        delay = max(delay, float(retry_after_seconds))
    return delay


class FailureCategory(StrEnum):
    """A failure in plain categories, for the history and diagnostics."""

    DNS = "dns"
    CONNECTION = "connection"
    TIMEOUT = "timeout"
    TLS = "tls"
    BLOCKED = "blocked"
    REDIRECT = "redirect"
    RATE_LIMITED = "rate_limited"
    SERVER_ERROR = "server_error"
    CLIENT_ERROR = "client_error"
    INVALID_RESPONSE = "invalid_response"
    TOO_LARGE = "too_large"
    CONTENT_TYPE = "content_type"
    INVALID_JSON = "invalid_json"
    INVALID_EXPRESSION = "invalid_expression"
    NO_MATCHES = "no_matches"
    ALL_IGNORED = "all_ignored"
    EXTRACTION = "extraction"
    INTERRUPTED = "interrupted"
    SETTINGS_CHANGED = "settings_changed"
    INTERNAL = "internal"


_CATEGORIES = {
    "dns_error": FailureCategory.DNS,
    "dns_timeout": FailureCategory.DNS,
    "connect_error": FailureCategory.CONNECTION,
    "timeout": FailureCategory.TIMEOUT,
    "tls_error": FailureCategory.TLS,
    "blocked_destination": FailureCategory.BLOCKED,
    "invalid_url": FailureCategory.BLOCKED,
    "invalid_redirect": FailureCategory.REDIRECT,
    "too_many_redirects": FailureCategory.REDIRECT,
    "bad_response": FailureCategory.INVALID_RESPONSE,
    "unsupported_encoding": FailureCategory.INVALID_RESPONSE,
    "response_too_large": FailureCategory.TOO_LARGE,
    "unsupported_content_type": FailureCategory.CONTENT_TYPE,
    "invalid_json": FailureCategory.INVALID_JSON,
    "invalid_expression": FailureCategory.INVALID_EXPRESSION,
    "no_matches": FailureCategory.NO_MATCHES,
    "all_content_ignored": FailureCategory.ALL_IGNORED,
    "too_many_matches": FailureCategory.EXTRACTION,
    "extraction_timeout": FailureCategory.EXTRACTION,
    "extraction_failed": FailureCategory.EXTRACTION,
    "interrupted": FailureCategory.INTERRUPTED,
    "url_changed": FailureCategory.SETTINGS_CHANGED,
}


def failure_category(code: str | None, http_status: int | None) -> FailureCategory | None:
    """None for a run that did not fail."""
    if code is None:
        return None
    if code == "http_error":
        if http_status == 429:
            return FailureCategory.RATE_LIMITED
        if http_status is not None and http_status >= 500:
            return FailureCategory.SERVER_ERROR
        return FailureCategory.CLIENT_ERROR
    return _CATEGORIES.get(code, FailureCategory.INTERNAL)
