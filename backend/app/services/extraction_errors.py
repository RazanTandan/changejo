"""Why reading the selected part of a page failed.

Shared by the extraction code (which may run in a worker process) and by
checks and the preview (which record or show the error). ``message`` is shown
to the user, so it must never contain page content, paths, or tracebacks.
"""

INVALID_EXPRESSION = "invalid_expression"
INVALID_JSON = "invalid_json"
NO_MATCHES = "no_matches"
ALL_CONTENT_IGNORED = "all_content_ignored"  # the ignore rules left nothing to compare
TOO_MANY_MATCHES = "too_many_matches"
EXTRACTION_TIMEOUT = "extraction_timeout"
EXTRACTION_FAILED = "extraction_failed"


class ExtractionError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message

    def __reduce__(self) -> tuple[type[ExtractionError], tuple[str, str]]:
        # Picklable with both arguments, so it can come back from a worker process.
        return (type(self), (self.code, self.message))
