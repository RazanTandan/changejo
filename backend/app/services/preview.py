"""Preview: fetch a URL and show the text a monitor would track. Saves nothing.

Unlike a check, a selector that matches nothing is not an error here: the
preview shows "0 matches" with an explanation, and saving is still allowed
(the part may appear later). The same goes for ignore rules (V3): a rule that
removes nothing, or rules that remove everything, are warnings here.
"""

import re
from dataclasses import dataclass

from app.core.config import Settings
from app.db.models import ExtractionMode
from app.services.comparison import NO_OPTIONS, ComparisonOptions
from app.services.content import PageContent
from app.services.errors import PageFetchError, ServiceError
from app.services.extraction_config import ExtractionConfig, accepts
from app.services.extraction_errors import ExtractionError
from app.services.extraction_runner import ExtractionRunner
from app.services.ignore_rules import KIND_LABELS, Rules
from app.services.safe_fetcher import FetchError, FetchResult, SafeFetcher

_NEEDS_JAVASCRIPT = re.compile(
    r"enable javascript|javascript is (?:disabled|required|not enabled)|"
    r"requires javascript|turn on javascript",
    re.IGNORECASE,
)

LITTLE_TEXT_CHARS = 500

WARNING_EMPTY = (
    "No readable text was found. The page may build its content with JavaScript, "
    "which this tool does not run, so it cannot be monitored reliably."
)
WARNING_JAVASCRIPT = (
    "The page says it needs JavaScript. This tool reads the page without running "
    "JavaScript, so the text below may not match what you see in a browser."
)
WARNING_LITTLE_TEXT = (
    "Only {length} characters of text were found. If the page shows more in your "
    "browser, it probably loads its content with JavaScript, which this tool does "
    "not run; that content will not be monitored."
)
WARNING_NO_MATCHES = (
    "Nothing on the page matches this {what}. Selectors see the HTML the server sends "
    "(the browser's “View page source”), not the page after JavaScript has run, which "
    "is what the browser's inspector shows. You can still save the monitor: its checks "
    "will fail with “no matches” until the part appears."
)
WARNING_NO_JSON_MATCHES = (
    "Nothing in the JSON matches this JSONPath. You can still save the monitor: its "
    "checks will fail with “no matches” until a matching value appears."
)
WARNING_NO_TEXT = (
    "The selected part contains no readable text. It may be hidden, a script or style, "
    "or filled in later by JavaScript, which this tool does not run."
)
WARNING_RULE_UNUSED = (
    "Ignore rule {number} ({kind} {expression}) removes nothing here. That is fine if what "
    "it is meant for comes and goes; otherwise check the rule."
)
WARNING_ALL_IGNORED = (
    "The ignore rules remove everything that is watched, so there would be nothing to "
    "compare: checks will fail until the rules leave something."
)
WARNING_TRUNCATED = (
    "The page has more text than the configured limit ({limit} characters). "
    "Only the first part is monitored; changes after it will not be detected."
)


class PreviewExtractionError(ServiceError):
    """The page was fetched but the expression could not be applied to it
    (invalid when run, too many matches, too slow). ``code`` is the extraction
    error code."""

    status_code = 422

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class PagePreview:
    fetch: FetchResult
    config: ExtractionConfig
    content: PageContent
    warnings: list[str]


async def preview_page(
    url: str,
    config: ExtractionConfig,
    rules: Rules = (),
    options: ComparisonOptions = NO_OPTIONS,
    *,
    fetcher: SafeFetcher,
    extraction: ExtractionRunner,
    settings: Settings,
) -> PagePreview:
    """``config``, ``rules`` and ``options`` must already be validated
    (``validate_config``, ``validate_rules``, ``validate_options``). The
    content includes the text before normalization (``raw_text``)."""
    try:
        result = await fetcher.fetch(url, accept=accepts(config.mode))
    except FetchError as exc:
        raise PageFetchError(exc.code, exc.message) from exc
    try:
        content = await extraction.run(
            result.body, result.charset, config, rules, options, keep_raw=True
        )
    except ExtractionError as exc:
        raise PreviewExtractionError(exc.code, exc.message) from exc
    if config.mode == ExtractionMode.HTML_FULL_PAGE:
        warnings = _warnings(content, settings)
    else:
        warnings = _selection_warnings(content, config, settings)
    warnings.extend(_rule_warnings(content, rules))
    return PagePreview(fetch=result, config=config, content=content, warnings=warnings)


def _selection_warnings(
    content: PageContent, config: ExtractionConfig, settings: Settings
) -> list[str]:
    warnings: list[str] = []
    if content.match_count == 0:
        if config.mode == ExtractionMode.JSON_PATH:
            warnings.append(WARNING_NO_JSON_MATCHES)
        else:
            what = "CSS selector" if config.mode == ExtractionMode.HTML_CSS_SELECTOR else "XPath"
            warnings.append(WARNING_NO_MATCHES.format(what=what))
    elif not content.text:
        warnings.append(WARNING_NO_TEXT)
    if content.truncated:
        warnings.append(WARNING_TRUNCATED.format(limit=settings.max_extracted_text_chars))
    return warnings


def _rule_warnings(content: PageContent, rules: Rules) -> list[str]:
    if not rules or content.match_count == 0:
        return []  # nothing selected: the "no matches" warning says it all
    if content.text and not content.comparison_text:
        return [WARNING_ALL_IGNORED]
    return [
        WARNING_RULE_UNUSED.format(
            number=number, kind=KIND_LABELS[rule.kind], expression=rule.expression
        )
        for number, (rule, count) in enumerate(
            zip(rules, content.ignore_counts, strict=True), start=1
        )
        if count == 0
    ]


def _warnings(content: PageContent, settings: Settings) -> list[str]:
    warnings: list[str] = []
    if not content.text:
        warnings.append(WARNING_EMPTY)
    elif len(content.text) < 1000 and _NEEDS_JAVASCRIPT.search(content.text):
        warnings.append(WARNING_JAVASCRIPT)
    elif len(content.text) < LITTLE_TEXT_CHARS:
        warnings.append(WARNING_LITTLE_TEXT.format(length=len(content.text)))
    if content.truncated:
        warnings.append(WARNING_TRUNCATED.format(limit=settings.max_extracted_text_chars))
    return warnings
