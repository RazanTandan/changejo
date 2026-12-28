"""The comparison representation (V3): what a check actually compares.

Every saved version keeps two texts:

- the **extracted text**: the watched part of the response (the whole page,
  the CSS/XPath selection, or the JSON), made comparable by the standard
  normalization (HTML) or canonical JSON;
- the **comparison text**: what is compared and hashed: the watched part
  without what the settings' ignore rules remove (``ignore_rules.py``), with
  the comparison options (V3 milestone 3). For a monitor without rules or
  options it is the extracted text itself.

A **comparison format** names the rules that turn one into the other. It is
stored on every saved version, and two versions are only compared if they
have the same format (as well as the same settings version and extractor
version), so changing these rules can never be mistaken for a page change.
Never change what a format produces; add a new one instead.

- ``text-1`` (HTML modes): the watched elements without those the ignore
  rules match inside them (rendered by the whole-page rules), then the
  standard normalization ``text-1`` (``normalization.py``), then the
  version's comparison options (below). Without rules or options: the
  extracted text.
- ``json-1`` (JSON modes): the watched values without what the ignore rules
  match inside them, as canonical JSON (``json_content.py``): sorted keys,
  arrays in their order, values and types as sent. No options.

Comparison options (V3 milestone 3) are part of a settings version
(``comparison_configs.normalization``), off by default, each explained in the
UI; changing one is a new settings version and a new baseline. There is one:

- ``ignore_case``: the comparison text is case-folded (``str.casefold``, then
  Unicode NFC again), so "Sold out" and "SOLD OUT" compare equal. HTML modes
  only: JSON values are data and are compared exactly.

Stored as ``{}`` (no options) or ``{"ignore_case": true}``.
"""

from dataclasses import dataclass
from typing import Any

from app.db.models import ExtractionMode
from app.services.errors import ValidationFailedError

TEXT_FORMAT = "text-1"
JSON_FORMAT = "json-1"

COMPARISON_FORMATS: dict[ExtractionMode, str] = {
    ExtractionMode.HTML_FULL_PAGE: TEXT_FORMAT,
    ExtractionMode.HTML_CSS_SELECTOR: TEXT_FORMAT,
    ExtractionMode.HTML_XPATH: TEXT_FORMAT,
    ExtractionMode.JSON_FULL: JSON_FORMAT,
    ExtractionMode.JSON_PATH: JSON_FORMAT,
}

_JSON_MODES = frozenset({ExtractionMode.JSON_FULL, ExtractionMode.JSON_PATH})


@dataclass(frozen=True)
class ComparisonOptions:
    ignore_case: bool = False


NO_OPTIONS = ComparisonOptions()


def options_from_json(value: dict[str, Any]) -> ComparisonOptions:
    """The options stored in a settings version (unknown keys are ignored)."""
    return ComparisonOptions(ignore_case=value.get("ignore_case") is True)


def options_to_json(options: ComparisonOptions) -> dict[str, Any]:
    return {"ignore_case": True} if options.ignore_case else {}


def validate_options(mode: ExtractionMode, options: ComparisonOptions) -> ComparisonOptions:
    """Check ``options`` for a monitor watching with ``mode``."""
    if options.ignore_case and mode in _JSON_MODES:
        raise ValidationFailedError(
            "Ignoring letter case only works for web pages: JSON values are compared "
            "exactly. Turn it off to watch JSON."
        )
    return options
