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
