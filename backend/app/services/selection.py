"""Select part of an HTML page with a CSS selector or an XPath expression.

Both read the static HTML the server returned (no JavaScript runs), parsed by
the same lxml parser as the whole-page mode. The result is a list of text
parts, one per match, in document order; ``content.process_content`` joins
and normalizes them.

What a match contributes:
- an element: its readable text, by the whole-page rules (scripts, styles and
  hidden elements inside it are left out). An element inside a removed or
  hidden element contributes nothing, as on the whole page. An element inside
  another match is not repeated: it is already part of the outer one.
- XPath only: a text node, attribute value or comment as its text; a single
  value (``count(//li)``, ``string(//h1)``, a comparison) as one value.

Validation is static and fast, so it can run in the API process. Selection
itself can be slow on hostile pages or expressions: it runs in a worker
process with a time limit (``extraction_runner.py``).

XPath safety: lxml evaluates XPath 1.0 in libxml2. No extension functions,
variables or namespaces are registered and EXSLT regular expressions are off,
so an expression can only call the standard XPath 1.0 functions.
"""

import re
from dataclasses import dataclass

import soupsieve
from bs4 import BeautifulSoup
from lxml import etree

from app.services.extraction import (
    decode_html,
    lxml_is_shown,
    lxml_page_title,
    page_title,
    parse_lxml,
    render_lxml_text,
    render_tag_text,
    tag_is_shown,
)
from app.services.extraction_errors import INVALID_EXPRESSION, TOO_MANY_MATCHES, ExtractionError

# The function library of XPath 1.0 (W3C XPath 1.0, section 4). Anything else
# is refused before it reaches libxml2.
XPATH_FUNCTIONS = frozenset(
    {
        "last", "position", "count", "id", "local-name", "namespace-uri", "name",
        "string", "concat", "starts-with", "contains", "substring-before",
        "substring-after", "substring", "string-length", "normalize-space", "translate",
        "boolean", "not", "true", "false", "lang", "number", "sum", "floor", "ceiling",
        "round",
    }
)  # fmt: skip
_NODE_TYPES = frozenset({"node", "text", "comment", "processing-instruction"})
_OPERATOR_NAMES = frozenset({"and", "or", "div", "mod"})

# XPath 1.0 tokens that matter for the static check: string literals (skipped),
# variable references, axis separators, and names (QNames) possibly followed by "(".
_XPATH_TOKENS = re.compile(
    r"""(?P<literal>"[^"]*"|'[^']*')"""
    r"|(?P<variable>\$)"
    r"|(?P<axis>::)"
    r"|(?P<name>[^\W\d][\w.\-]*(?::(?!:)(?:[^\W\d]|\*)[\w.\-]*)?)(?P<call>\s*\()?"
)


@dataclass(frozen=True)
class Selection:
    parts: list[str]  # raw (not yet normalized) text of each match, in document order
    match_count: int
    title: str | None
    encoding: str | None


def compile_css(selector: str) -> soupsieve.SoupSieve:
    try:
        return soupsieve.compile(selector)
    except soupsieve.SelectorSyntaxError as exc:
        raise ExtractionError(
            INVALID_EXPRESSION, f"This is not a valid CSS selector: {_first_sentence(exc)}"
        ) from None


def compile_xpath(expression: str) -> etree.XPath:
    _check_xpath_names(expression)
    try:
        return etree.XPath(expression, regexp=False, smart_strings=False)
    except etree.XPathError as exc:
        raise ExtractionError(
            INVALID_EXPRESSION, f"This is not a valid XPath 1.0 expression ({exc})"
        ) from None


def select_css(body: bytes, charset: str | None, selector: str, *, max_matches: int) -> Selection:
    compiled = compile_css(selector)
    markup, encoding = decode_html(body, charset)
    soup = BeautifulSoup(markup, "lxml")
    # Stop looking after one too many, so a selector like "*" cannot build a huge list.
    matches = compiled.select(soup, limit=max_matches + 1)
    _check_count(len(matches), max_matches, "CSS selector")
    matched = {id(tag) for tag in matches}
    parts = [
        render_tag_text(tag) if tag_is_shown(tag) else ""
        for tag in matches
        if not any(id(parent) in matched for parent in tag.parents)
    ]
    return Selection(parts, len(matches), page_title(soup), encoding)


def select_xpath(
    body: bytes, charset: str | None, expression: str, *, max_matches: int
) -> Selection:
    compiled = compile_xpath(expression)
    markup, encoding = decode_html(body, charset)
    root = parse_lxml(markup)
    try:
        result = compiled(root.getroottree())
    except etree.XPathError as exc:
        raise ExtractionError(INVALID_EXPRESSION, _xpath_eval_message(exc)) from None
    title = lxml_page_title(root)
    if not isinstance(result, list):
        return Selection([_xpath_value(result)], 1, title, encoding)
    _check_count(len(result), max_matches, "XPath expression")
    matched = {id(item) for item in result if isinstance(item, etree._Element)}
    parts: list[str] = []
    for item in result:
        if isinstance(item, str):  # text node or attribute value
            parts.append(item)
        elif not isinstance(item.tag, str):  # comment or processing instruction
            parts.append(item.text or "")
        elif not any(id(a) in matched for a in item.iterancestors()):
            parts.append(render_lxml_text(item) if lxml_is_shown(item) else "")
    return Selection(parts, len(result), title, encoding)


def _check_count(count: int, max_matches: int, what: str) -> None:
    if count > max_matches:
        raise ExtractionError(
            TOO_MANY_MATCHES,
            f"The {what} matches more than {max_matches:,} parts of the page. "
            "Make it more specific.",
        )


def _check_xpath_names(expression: str) -> None:
    """Refuse functions outside XPath 1.0, variables, and namespace prefixes.

    lxml only finds these when the expression runs, and running it here could
    be slow; a token scan is linear and gives clearer messages.
    """
    for token in _XPATH_TOKENS.finditer(expression):
        if token["variable"]:
            raise ExtractionError(
                INVALID_EXPRESSION, "Variables ($name) are not supported in XPath expressions."
            )
        name = token["name"]
        if not name:
            continue
        if ":" in name:
            raise ExtractionError(
                INVALID_EXPRESSION,
                f"Namespace prefixes such as “{name.split(':')[0]}:” are not supported: "
                "pages are read as HTML, without namespaces.",
            )
        if token["call"] and name not in _NODE_TYPES and name not in _OPERATOR_NAMES:
            if name not in XPATH_FUNCTIONS:
                raise ExtractionError(
                    INVALID_EXPRESSION,
                    f"“{name}()” is not an XPath 1.0 function. Only the standard XPath 1.0 "
                    "functions can be used.",
                )


def _xpath_eval_message(exc: etree.XPathError) -> str:
    # libxml2's messages are short and fixed ("Invalid number of arguments");
    # they never contain page content.
    return f"The XPath expression could not be evaluated ({exc})"


def _xpath_value(value: object) -> str:
    """A single XPath value as text, the way XPath's string() writes it."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        if value != value:
            return "NaN"
        if value in (float("inf"), float("-inf")):
            return "Infinity" if value > 0 else "-Infinity"
        return str(int(value)) if value.is_integer() else repr(value)
    return str(value)


def _first_sentence(exc: Exception) -> str:
    message = str(exc).splitlines()[0] if str(exc) else "syntax error"
    return message.split(". If ")[0].rstrip(".")
