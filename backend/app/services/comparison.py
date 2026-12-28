"""The comparison representation (V3): what a check actually compares.

Every saved version keeps two texts:

- the **extracted text**: the watched part of the response (the whole page,
  the CSS/XPath selection, or the JSON), made comparable by the standard
  normalization (HTML) or canonical JSON;
- the **comparison text**: what is compared and hashed. Ignore rules (V3
  milestone 2) and comparison options (milestone 3) make it differ; until
  then, and for every monitor without them, it is the extracted text itself.

A **comparison format** names the rules that turn one into the other. It is
stored on every saved version, and two versions are only compared if they
have the same format (as well as the same settings version and extractor
version), so changing these rules can never be mistaken for a page change.
Never change what a format produces; add a new one instead.

- ``text-1`` (HTML modes): the standard normalization ``text-1``
  (``normalization.py``), nothing removed or changed on top of it.
- ``json-1`` (JSON modes): canonical JSON (``json_content.py``): sorted keys,
  arrays in their order, values and types as sent.
"""

from app.db.models import ExtractionMode

TEXT_FORMAT = "text-1"
JSON_FORMAT = "json-1"

COMPARISON_FORMATS: dict[ExtractionMode, str] = {
    ExtractionMode.HTML_FULL_PAGE: TEXT_FORMAT,
    ExtractionMode.HTML_CSS_SELECTOR: TEXT_FORMAT,
    ExtractionMode.HTML_XPATH: TEXT_FORMAT,
    ExtractionMode.JSON_FULL: JSON_FORMAT,
    ExtractionMode.JSON_PATH: JSON_FORMAT,
}
