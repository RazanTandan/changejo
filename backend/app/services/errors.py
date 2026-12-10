"""Errors raised by services and turned into consistent JSON API responses.

Every error response has the shape ``{"detail": "<safe message>", "code": "<id>"}``.
Messages must be safe to show the user: no paths, settings, or stack traces.
"""


class ServiceError(Exception):
    status_code = 400
    code = "bad_request"

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class NotFoundError(ServiceError):
    status_code = 404
    code = "not_found"


class ValidationFailedError(ServiceError):
    status_code = 422
    code = "validation_error"


class PageFetchError(ServiceError):
    """Fetching a page failed. ``code`` is the fetcher's error code.

    422 when the URL itself is the problem (invalid or blocked); otherwise 502
    (Bad Gateway: the remote website failed, not this application).
    """

    _USER_INPUT_CODES = frozenset({"invalid_url", "blocked_destination"})

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = 422 if code in self._USER_INPUT_CODES else 502
