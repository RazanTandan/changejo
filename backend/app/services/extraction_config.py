"""A monitor's extraction settings: which part of the response it compares.

    html_full_page     the readable text of the whole page (V1 behavior, the default)
    html_css_selector  text of the elements a CSS selector matches        (V2-2)
    html_xpath         text of the nodes/values an XPath matches           (V2-2)
    json_full          the whole JSON document, in a canonical form        (V2-3)
    json_path          the values a JSONPath expression selects            (V2-3)

Changing the settings changes what is compared, so it starts a new baseline,
exactly like changing the URL (see services/monitors.py). Each observation
stores the settings that produced it.

Only the modes in ``AVAILABLE_MODES`` can be chosen; the others are refused
until the milestone that implements them adds them there.
"""

from dataclasses import dataclass

from app.db.models import EXPRESSION_MODES, ExtractionMode
from app.services.errors import ValidationFailedError

AVAILABLE_MODES = frozenset({ExtractionMode.HTML_FULL_PAGE})

_LABELS = {
    ExtractionMode.HTML_FULL_PAGE: "Whole page",
    ExtractionMode.HTML_CSS_SELECTOR: "Part of the page (CSS selector)",
    ExtractionMode.HTML_XPATH: "Part of the page (XPath)",
    ExtractionMode.JSON_FULL: "Whole JSON",
    ExtractionMode.JSON_PATH: "JSON values (JSONPath)",
}


class ExtractionModeUnavailableError(ValidationFailedError):
    code = "extraction_mode_unavailable"


@dataclass(frozen=True)
class ExtractionConfig:
    mode: ExtractionMode = ExtractionMode.HTML_FULL_PAGE
    expression: str | None = None


FULL_PAGE = ExtractionConfig()


def label(mode: ExtractionMode) -> str:
    return _LABELS[mode]


def needs_expression(mode: ExtractionMode) -> bool:
    return mode in EXPRESSION_MODES


def validate_config(mode: ExtractionMode, expression: str | None) -> ExtractionConfig:
    """Check that ``mode`` can be used and has an expression exactly when it needs one."""
    if mode not in AVAILABLE_MODES:
        raise ExtractionModeUnavailableError(
            f"“{label(mode)}” is not available yet in this version of ChangeJo"
        )
    if needs_expression(mode):
        if not expression:
            raise ValidationFailedError(f"“{label(mode)}” needs an expression")
    elif expression is not None:
        raise ValidationFailedError(f"“{label(mode)}” does not use an expression")
    return ExtractionConfig(mode, expression)
