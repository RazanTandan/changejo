"""Which failures are retried, after how long, and how they are named (retry_policy.py)."""

import pytest

from app.services.retry_policy import (
    MAX_RETRIES,
    RETRY_DELAYS_SECONDS,
    FailureCategory,
    failure_category,
    is_temporary,
    retry_delay_seconds,
)


def test_two_retries_after_about_one_and_five_minutes() -> None:
    assert MAX_RETRIES == 2
    assert RETRY_DELAYS_SECONDS == (60.0, 300.0)
    assert retry_delay_seconds(1, retry_after_seconds=None, jitter=0) == 60
    assert retry_delay_seconds(2, retry_after_seconds=None, jitter=0) == 300


@pytest.mark.parametrize(("jitter", "delay"), [(-1, 48), (1, 72), (5, 72), (-9, 48)])
def test_jitter_is_at_most_twenty_percent(jitter: float, delay: float) -> None:
    assert retry_delay_seconds(1, retry_after_seconds=None, jitter=jitter) == pytest.approx(delay)


def test_retry_after_only_ever_lengthens_the_wait() -> None:
    assert retry_delay_seconds(1, retry_after_seconds=600, jitter=0) == 600
    assert retry_delay_seconds(2, retry_after_seconds=10, jitter=0) == 300


@pytest.mark.parametrize(
    ("code", "status", "temporary"),
    [
        ("timeout", None, True),
        ("connect_error", None, True),
        ("dns_timeout", None, True),
        ("bad_response", None, True),
        ("http_error", 429, True),
        ("http_error", 500, True),
        ("http_error", 502, True),
        ("http_error", 503, True),
        ("http_error", 504, True),
        ("http_error", 501, False),
        ("http_error", 505, False),
        ("http_error", 404, False),
        ("http_error", 410, False),
        ("http_error", 403, False),
        ("http_error", 304, False),
        ("http_error", None, False),
        ("dns_error", None, False),
        ("tls_error", None, False),
        ("blocked_destination", None, False),
        ("invalid_url", None, False),
        ("invalid_redirect", None, False),
        ("too_many_redirects", None, False),
        ("response_too_large", None, False),
        ("unsupported_content_type", None, False),
        ("unsupported_encoding", None, False),
        ("invalid_json", None, False),
        ("invalid_expression", None, False),
        ("no_matches", None, False),
        ("too_many_matches", None, False),
        ("extraction_timeout", None, False),
        ("extraction_failed", None, False),
        ("internal_error", None, False),
        ("interrupted", None, False),
        ("url_changed", None, False),
        ("something_new", None, False),
    ],
)
def test_only_temporary_failures_are_retried(
    code: str, status: int | None, temporary: bool
) -> None:
    assert is_temporary(code, status) is temporary


@pytest.mark.parametrize(
    ("code", "status", "category"),
    [
        (None, None, None),
        ("http_error", 429, FailureCategory.RATE_LIMITED),
        ("http_error", 503, FailureCategory.SERVER_ERROR),
        ("http_error", 500, FailureCategory.SERVER_ERROR),
        ("http_error", 404, FailureCategory.CLIENT_ERROR),
        ("http_error", None, FailureCategory.CLIENT_ERROR),
        ("timeout", None, FailureCategory.TIMEOUT),
        ("dns_error", None, FailureCategory.DNS),
        ("no_matches", None, FailureCategory.NO_MATCHES),
        ("url_changed", None, FailureCategory.SETTINGS_CHANGED),
        ("internal_error", None, FailureCategory.INTERNAL),
        ("never_seen_before", None, FailureCategory.INTERNAL),
    ],
)
def test_failure_categories(
    code: str | None, status: int | None, category: FailureCategory | None
) -> None:
    assert failure_category(code, status) == category
