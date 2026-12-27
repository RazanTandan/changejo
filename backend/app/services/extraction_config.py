"""A monitor's extraction settings: which part of the response it compares.

    html_full_page     the readable text of the whole page (V1 behavior, the default)
    html_css_selector  text of the elements a CSS selector matches
    html_xpath         text of the nodes/values an XPath 1.0 expression matches
    json_full          the whole JSON document, in a canonical form
    json_path          the values a JSONPath (RFC 9535) expression selects

Changing the settings changes what is compared, so it starts a new baseline,
exactly like changing the URL (see services/monitors.py). Each observation
stores the settings that produced it.

Only the modes in ``AVAILABLE_MODES`` can be chosen (since V2-3, all five);
a future mode stays refused until it is added there. Expressions are
checked when they are saved (syntax, and for XPath only standard functions);
see services/selection.py.
"""

from dataclasses import dataclass
from typing import Literal

from app.db.models import EXPRESSION_MODES, ExtractionMode
from app.services.errors import ValidationFailedError
from app.services.extraction_errors import INVALID_EXPRESSION, ExtractionError
from app.services.json_content import compile_jsonpath
from app.services.selection import compile_css, compile_xpath

AVAILABLE_MODES = frozenset(ExtractionMode)
JSON_MODES = frozenset({ExtractionMode.JSON_FULL, ExtractionMode.JSON_PATH})

_LABELS = {
    ExtractionMode.HTML_FULL_PAGE: "Whole page",
    ExtractionMode.HTML_CSS_SELECTOR: "Part of the page (CSS selector)",
    ExtractionMode.HTML_XPATH: "Part of the page (XPath)",
    ExtractionMode.JSON_FULL: "Whole JSON",
    ExtractionMode.JSON_PATH: "JSON values (JSONPath)",
}


class ExtractionModeUnavailableError(ValidationFailedError):
    code = "extraction_mode_unavailable"


class InvalidExpressionError(ValidationFailedError):
    code = INVALID_EXPRESSION


@dataclass(frozen=True)
class ExtractionConfig:
    mode: ExtractionMode = ExtractionMode.HTML_FULL_PAGE
    expression: str | None = None


FULL_PAGE = ExtractionConfig()


def label(mode: ExtractionMode) -> str:
    return _LABELS[mode]


def needs_expression(mode: ExtractionMode) -> bool:
    return mode in EXPRESSION_MODES


def accepts(mode: ExtractionMode) -> Literal["html", "json"]:
    """What the fetcher must accept for ``mode``: an HTML page or a JSON document."""
    return "json" if mode in JSON_MODES else "html"


def validate_config(mode: ExtractionMode, expression: str | None) -> ExtractionConfig:
    """Check that ``mode`` can be used and has an expression exactly when it needs one."""
    if mode not in AVAILABLE_MODES:
        raise ExtractionModeUnavailableError(
            f"“{label(mode)}” is not available yet in this version of ChangeJo"
        )
    if needs_expression(mode):
        if not expression:
            raise ValidationFailedError(f"“{label(mode)}” needs an expression")
        check_expression(mode, expression)
    elif expression is not None:
        raise ValidationFailedError(f"“{label(mode)}” does not use an expression")
    return ExtractionConfig(mode, expression)


def check_expression(mode: ExtractionMode, expression: str) -> None:
    """Static check (fast, safe in the API process): raises ``InvalidExpressionError``."""
    try:
        if mode == ExtractionMode.HTML_CSS_SELECTOR:
            compile_css(expression)
        elif mode == ExtractionMode.HTML_XPATH:
            compile_xpath(expression)
        elif mode == ExtractionMode.JSON_PATH:
            compile_jsonpath(expression)
    except ExtractionError as exc:
        raise InvalidExpressionError(exc.message) from None
