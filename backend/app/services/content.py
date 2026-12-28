"""Response bytes -> normalized text + fingerprint.

The single pipeline used by both the preview and scheduled checks, so a page
is always processed the same way. ``process_content`` chooses the extraction
from the monitor's settings:

    whole page (V1):  extract_text -> normalize_text -> (bounded length) -> text
    CSS / XPath:      select_* -> parts joined by a blank line -> normalize_text -> ...
    JSON:             parse_json -> [select_json] -> canonical_json -> (bounded) -> text

    then (V3):        the same, without what the ignore rules remove (services/ignore_rules.py)
                      -> comparison_text (services/comparison.py) -> content_hash

JSON text is not passed through ``normalize_text``: its strings are data, and
canonical JSON is already free of formatting noise.

A selection that matches nothing gives empty text with ``match_count == 0``;
the caller decides what that means (the preview shows it, a check fails).
"""

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from app.db.models import ExtractionMode
from app.services.comparison import JSON_FORMAT, TEXT_FORMAT
from app.services.extraction import EXTRACTOR_VERSION, extract_text
from app.services.extraction_config import ExtractionConfig
from app.services.extraction_errors import ExtractionError
from app.services.fingerprint import content_hash
from app.services.ignore_rules import Rules
from app.services.json_content import (
    Location,
    canonical_json,
    compile_jsonpath,
    parse_json,
    remove_json_matches,
    select_json_nodes,
)
from app.services.normalization import normalize_text
from app.services.selection import Selection, select_css, select_xpath, whole_page

# Per-mode extractor versions: bump one when that mode's rules change, so only
# monitors of that mode start a new baseline.
CSS_EXTRACTOR_VERSION = "css-1"
XPATH_EXTRACTOR_VERSION = "xpath-1"
JSON_EXTRACTOR_VERSION = "json-1"
JSONPATH_EXTRACTOR_VERSION = "jsonpath-1"
DEFAULT_MAX_MATCHES = 1000

# What each mode's extraction currently produces (used to decide whether a
# 304 "not modified" may stand for the last saved text: only if that text was
# made by today's rules).
EXTRACTOR_VERSIONS: dict[ExtractionMode, str] = {
    ExtractionMode.HTML_FULL_PAGE: EXTRACTOR_VERSION,
    ExtractionMode.HTML_CSS_SELECTOR: CSS_EXTRACTOR_VERSION,
    ExtractionMode.HTML_XPATH: XPATH_EXTRACTOR_VERSION,
    ExtractionMode.JSON_FULL: JSON_EXTRACTOR_VERSION,
    ExtractionMode.JSON_PATH: JSONPATH_EXTRACTOR_VERSION,
}


@dataclass(frozen=True)
class PageContent:
    text: str  # extracted: normalized, possibly truncated to the configured limit
    # What is compared: the same as ``text`` until V3 adds ignore rules and
    # comparison options. ``content_hash`` is its SHA-256.
    comparison_text: str
    comparison_format: str  # see services/comparison.py
    content_hash: str
    title: str | None
    truncated: bool  # True if the page had more text than the limit
    full_length: int  # length of the normalized text before truncation
    encoding: str | None
    extractor_version: str
    match_count: int | None = None  # elements/values matched; None for whole page/JSON
    # Per ignore rule: how many elements/values it removed inside the watched
    # part (V3). Empty: no rules.
    ignore_counts: tuple[int, ...] = ()


def process_content(
    body: bytes,
    charset: str | None,
    config: ExtractionConfig,
    *,
    max_chars: int,
    max_matches: int = DEFAULT_MAX_MATCHES,
    rules: Rules = (),
) -> PageContent:
    """CPU-bound. Use ``ExtractionRunner`` from async code: it runs the
    expression modes and ignore rules in a worker process with a time limit.

    Never falls back to another mode: a mode this version can't process is an
    error, not the whole page. Raises ``ExtractionError`` for an invalid
    expression or rule, or too many matches. ``rules`` must suit the mode
    (``ignore_rules.validate_rules``).
    """
    if config.mode == ExtractionMode.HTML_FULL_PAGE:
        if not rules:
            return process_html(body, charset, max_chars=max_chars)
        page = whole_page(body, charset, rules=rules, max_matches=max_matches)
        return _from_selection(page, EXTRACTOR_VERSION, max_chars=max_chars, whole=True)
    if config.mode == ExtractionMode.HTML_CSS_SELECTOR and config.expression:
        selection = select_css(
            body, charset, config.expression, max_matches=max_matches, rules=rules
        )
        return _from_selection(selection, CSS_EXTRACTOR_VERSION, max_chars=max_chars)
    if config.mode == ExtractionMode.HTML_XPATH and config.expression:
        selection = select_xpath(
            body, charset, config.expression, max_matches=max_matches, rules=rules
        )
        return _from_selection(selection, XPATH_EXTRACTOR_VERSION, max_chars=max_chars)
    if config.mode == ExtractionMode.JSON_FULL:
        queries = _json_rules(rules)
        document = parse_json(body)
        return _json_content(
            document,
            [((), document)],
            queries,
            JSON_EXTRACTOR_VERSION,
            None,
            max_chars,
            max_matches,
        )
    if config.mode == ExtractionMode.JSON_PATH and config.expression:
        query = compile_jsonpath(config.expression)  # a bad expression is reported first
        queries = _json_rules(rules)
        document = parse_json(body)
        nodes = select_json_nodes(document, query, max_matches=max_matches)
        return _json_content(
            document, nodes, queries, JSONPATH_EXTRACTOR_VERSION, len(nodes), max_chars, max_matches
        )
    raise ValueError(f"Extraction mode {config.mode} is not implemented")


def process_html(body: bytes, charset: str | None, *, max_chars: int) -> PageContent:
    """CPU-bound (HTML parsing): call via ``asyncio.to_thread`` from async code."""
    page = extract_text(body, charset)
    text, truncated, full_length = _limit(normalize_text(page.text), max_chars)
    return PageContent(
        text=text,
        comparison_text=text,
        comparison_format=TEXT_FORMAT,
        content_hash=content_hash(text),
        title=page.title,
        truncated=truncated,
        full_length=full_length,
        encoding=page.encoding,
        extractor_version=EXTRACTOR_VERSION,
    )


def _from_selection(
    selection: Selection, extractor_version: str, *, max_chars: int, whole: bool = False
) -> PageContent:
    text, truncated, full_length = _limit(_joined(selection.parts), max_chars)
    compared = text
    if selection.compared_parts is not None:
        compared, _, _ = _limit(_joined(selection.compared_parts), max_chars)
    return PageContent(
        text=text,
        comparison_text=compared,
        comparison_format=TEXT_FORMAT,
        content_hash=content_hash(compared),
        title=selection.title,
        truncated=truncated,
        full_length=full_length,
        encoding=selection.encoding,
        extractor_version=extractor_version,
        match_count=None if whole else selection.match_count,
        ignore_counts=selection.ignore_counts,
    )


def _joined(parts: list[str]) -> str:
    # Each part is normalized on its own first, so a blank line always separates
    # two matches (normalizing the joined text keeps at most one blank line).
    # (The whole page is a single part: this is exactly normalize_text.)
    normalized = (normalize_text(part) for part in parts)
    return normalize_text("\n\n".join(part for part in normalized if part))


def _json_rules(rules: Rules) -> list[Any]:
    queries = []
    for number, rule in enumerate(rules, start=1):
        try:
            queries.append(compile_jsonpath(rule.expression))
        except ExtractionError as exc:
            raise ExtractionError(exc.code, f"Ignore rule {number}: {exc.message}") from None
    return queries


def _json_content(
    document: Any,
    watched: list[tuple[Location, Any]],
    rules: list[Any],
    extractor_version: str,
    match_count: int | None,
    max_chars: int,
    max_matches: int,
) -> PageContent:
    text, truncated, full_length = _limit(_json_text(v for _, v in watched), max_chars)
    compared = text
    counts: tuple[int, ...] = ()
    if rules:
        removal = remove_json_matches(document, watched, rules, max_matches=max_matches)
        compared, _, _ = _limit(_json_text(removal.values), max_chars)
        counts = removal.counts
    return PageContent(
        text=text,
        comparison_text=compared,
        comparison_format=JSON_FORMAT,
        content_hash=content_hash(compared),
        title=None,
        truncated=truncated,
        full_length=full_length,
        encoding="utf-8",
        extractor_version=extractor_version,
        match_count=match_count,
        ignore_counts=counts,
    )


def _json_text(values: Iterable[Any]) -> str:
    return "\n\n".join(canonical_json(value) for value in values)


def _limit(text: str, max_chars: int) -> tuple[str, bool, int]:
    """``text`` bounded to ``max_chars``, whether it was cut, and its full length."""
    if len(text) <= max_chars:
        return text, False, len(text)
    return _truncate_at_line(text, max_chars), True, len(text)


def _truncate_at_line(text: str, max_chars: int) -> str:
    """Keep at most ``max_chars``, ending on a whole line when possible, so the
    result stays normalized and the cut point is deterministic."""
    cut = text[:max_chars]
    newline = cut.rfind("\n")
    if newline > max_chars // 2:
        cut = cut[:newline]
    return cut.rstrip()
