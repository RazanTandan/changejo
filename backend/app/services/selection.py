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

Ignore rules (V3, ``ignore_rules.py``) are applied here too: each rule's
matches inside the watched part (the whole page, or the shown matches of the
selection) are skipped when the compared text is rendered. A rule of the other
kind than the tree in use (an XPath rule on a CSS selection, say) runs on its
own tree; its matches are carried over by document position, checked by tag
name. Both trees come from the same parser and have the same elements in the
same order; if they ever differ, the check fails instead of guessing.
"""

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from functools import cached_property
from typing import TYPE_CHECKING, Literal

import soupsieve
from bs4 import BeautifulSoup, Tag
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
from app.services.extraction_errors import (
    EXTRACTION_FAILED,
    INVALID_EXPRESSION,
    TOO_MANY_MATCHES,
    ExtractionError,
)

if TYPE_CHECKING:
    from app.services.ignore_rules import IgnoreRule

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
    # With ignore rules: each part without what the rules removed, and how
    # many elements each rule removed. None / (): no rules.
    compared_parts: list[str] | None = None
    ignore_counts: tuple[int, ...] = ()


class ParsedPage:
    """One decoded page. Each tree is parsed at most once, when first needed."""

    def __init__(self, body: bytes, charset: str | None) -> None:
        self.markup, self.encoding = decode_html(body, charset)

    @cached_property
    def soup(self) -> BeautifulSoup:
        return BeautifulSoup(self.markup, "lxml")

    @cached_property
    def lxml_root(self) -> etree._Element:
        return parse_lxml(self.markup)

    @cached_property
    def soup_elements(self) -> list[Tag]:
        return [item for item in self.soup.descendants if isinstance(item, Tag)]

    @cached_property
    def lxml_elements(self) -> list[etree._Element]:
        return [item for item in self.lxml_root.iter() if isinstance(item.tag, str)]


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


def whole_page(
    body: bytes, charset: str | None, *, rules: Sequence[IgnoreRule], max_matches: int
) -> Selection:
    """The whole page's text, with and without what ``rules`` remove (one part)."""
    page = ParsedPage(body, charset)
    removal = remove_by_rules(page, rules, "soup", roots=None, max_matches=max_matches)
    return Selection(
        [render_tag_text(page.soup)],
        1,
        page_title(page.soup),
        page.encoding,
        [render_tag_text(page.soup, removal.skip)],
        removal.counts,
    )


def select_css(
    body: bytes,
    charset: str | None,
    selector: str,
    *,
    max_matches: int,
    rules: Sequence[IgnoreRule] = (),
) -> Selection:
    compiled = compile_css(selector)
    page = ParsedPage(body, charset)
    # Stop looking after one too many, so a selector like "*" cannot build a huge list.
    matches = compiled.select(page.soup, limit=max_matches + 1)
    _check_count(len(matches), max_matches, "CSS selector")
    matched = {id(tag) for tag in matches}
    shown = [
        tag if tag_is_shown(tag) else None
        for tag in matches
        if not any(id(parent) in matched for parent in tag.parents)
    ]
    parts = [render_tag_text(tag) if tag is not None else "" for tag in shown]
    compared: list[str] | None = None
    counts: tuple[int, ...] = ()
    if rules:
        roots = [tag for tag in shown if tag is not None]
        removal = remove_by_rules(page, rules, "soup", roots=roots, max_matches=max_matches)
        compared = [render_tag_text(tag, removal.skip) if tag is not None else "" for tag in shown]
        counts = removal.counts
    return Selection(parts, len(matches), page_title(page.soup), page.encoding, compared, counts)


def select_xpath(
    body: bytes,
    charset: str | None,
    expression: str,
    *,
    max_matches: int,
    rules: Sequence[IgnoreRule] = (),
) -> Selection:
    compiled = compile_xpath(expression)
    page = ParsedPage(body, charset)
    root = page.lxml_root
    try:
        result = compiled(root.getroottree())
    except etree.XPathError as exc:
        raise ExtractionError(INVALID_EXPRESSION, _xpath_eval_message(exc)) from None
    title = lxml_page_title(root)
    if not isinstance(result, list):
        # A single value: nothing in it can be ignored, but the rules still run
        # (an invalid rule must fail here as it would anywhere else).
        value = _xpath_value(result)
        removal = remove_by_rules(page, rules, "lxml", roots=[], max_matches=max_matches)
        return Selection(
            [value], 1, title, page.encoding, [value] if rules else None, removal.counts
        )
    _check_count(len(result), max_matches, "XPath expression")
    matched = {id(item) for item in result if isinstance(item, etree._Element)}
    # Each part: its text, or the element to render (None: inside a removed
    # or hidden element, so it adds nothing).
    pieces: list[str | etree._Element | None] = []
    for item in result:
        if isinstance(item, str):  # text node or attribute value
            pieces.append(item)
        elif not isinstance(item.tag, str):  # comment or processing instruction
            pieces.append(item.text or "")
        elif not any(id(a) in matched for a in item.iterancestors()):
            pieces.append(item if lxml_is_shown(item) else None)
    parts = [_xpath_part(piece) for piece in pieces]
    compared: list[str] | None = None
    counts: tuple[int, ...] = ()
    if rules:
        roots = [piece for piece in pieces if isinstance(piece, etree._Element)]
        removal = remove_by_rules(page, rules, "lxml", roots=roots, max_matches=max_matches)
        compared = [_xpath_part(piece, removal.skip) for piece in pieces]
        counts = removal.counts
    return Selection(parts, len(result), title, page.encoding, compared, counts)


def _xpath_part(piece: str | etree._Element | None, skip: frozenset[int] = frozenset()) -> str:
    if piece is None:
        return ""
    if isinstance(piece, str):
        return piece
    return render_lxml_text(piece, skip)


# --- ignore rules ---------------------------------------------------------------

Tree = Literal["soup", "lxml"]
Element = Tag | etree._Element


@dataclass(frozen=True)
class Removal:
    skip: frozenset[int]  # id() of the removed elements, in the tree in use
    counts: tuple[int, ...]  # per rule: elements it removed inside the watched part
    # The removed elements themselves. lxml makes its Python element objects on
    # demand, and an id() only stays unique while its object is alive: holding
    # them here keeps ``skip`` valid while the text is rendered.
    elements: tuple[Element, ...] = ()


def remove_by_rules(
    page: ParsedPage,
    rules: Sequence[IgnoreRule],
    tree: Tree,
    *,
    roots: Sequence[Element] | None,
    max_matches: int,
) -> Removal:
    """What ``rules`` remove from the watched part of ``page``.

    ``tree``: the tree the watched part is rendered from. ``roots``: the
    watched elements (in that tree); None means the whole page. A match
    counts (and is removed) only if it is inside the watched part and shown
    (not inside an element the text leaves out anyway).
    """
    root_ids = None if roots is None else {id(root) for root in roots}
    removed: list[Element] = []
    counts: list[int] = []
    for number, rule in enumerate(rules, start=1):
        found = _rule_matches(page, rule, number, max_matches)
        own_tree: Tree = "soup" if rule.kind == "css" else "lxml"
        if own_tree != tree:
            found = _carry_over(page, found, tree)
        count = 0
        for element in found:
            if _inside_and_shown(element, root_ids):
                removed.append(element)
                count += 1
        counts.append(count)
    return Removal(frozenset(map(id, removed)), tuple(counts), tuple(removed))


def _rule_matches(
    page: ParsedPage, rule: IgnoreRule, number: int, max_matches: int
) -> Sequence[Element]:
    what = f"Ignore rule {number}"
    if rule.kind == "css":
        try:
            compiled = compile_css(rule.expression)
        except ExtractionError as exc:
            raise ExtractionError(exc.code, f"{what}: {exc.message}") from None
        found: Sequence[Element] = compiled.select(page.soup, limit=max_matches + 1)
    else:
        try:
            result = compile_xpath(rule.expression)(page.lxml_root.getroottree())
        except ExtractionError as exc:
            raise ExtractionError(exc.code, f"{what}: {exc.message}") from None
        except etree.XPathError as exc:
            raise ExtractionError(
                INVALID_EXPRESSION, f"{what}: {_xpath_eval_message(exc)}"
            ) from None
        if not isinstance(result, list) or not all(
            isinstance(item, etree._Element) and isinstance(item.tag, str) for item in result
        ):
            raise ExtractionError(
                INVALID_EXPRESSION,
                f"{what}: an XPath ignore rule must select elements (for example "
                "//span[@class='date']), not text, attributes or values.",
            )
        found = result
    if len(found) > max_matches:
        raise ExtractionError(
            TOO_MANY_MATCHES,
            f"{what} matches more than {max_matches:,} parts of the page. Make it more specific.",
        )
    return found


def _carry_over(page: ParsedPage, found: Iterable[Element], tree: Tree) -> list[Element]:
    source: Sequence[Element] = page.lxml_elements if tree == "soup" else page.soup_elements
    target: Sequence[Element] = page.soup_elements if tree == "soup" else page.lxml_elements
    if len(source) != len(target):
        raise _trees_differ()
    position = {id(element): index for index, element in enumerate(source)}
    carried: list[Element] = []
    for element in found:
        index = position.get(id(element))
        if index is None:
            raise _trees_differ()
        counterpart = target[index]
        if _tag_name(counterpart) != _tag_name(element):
            raise _trees_differ()
        carried.append(counterpart)
    return carried


def _tag_name(element: Element) -> str:
    return element.name if isinstance(element, Tag) else str(element.tag)


def _inside_and_shown(element: Element, root_ids: set[int] | None) -> bool:
    if isinstance(element, Tag):
        if not tag_is_shown(element):
            return False
        chain: Iterable[object] = (element, *element.parents)
    else:
        if not lxml_is_shown(element):
            return False
        chain = (element, *element.iterancestors())
    return root_ids is None or any(id(item) in root_ids for item in chain)


def _trees_differ() -> ExtractionError:
    return ExtractionError(
        EXTRACTION_FAILED,
        "This page's HTML is read slightly differently for CSS selectors and for XPath, so "
        "the two can't be mixed on it: use CSS ignore rules for the whole page or a CSS "
        "selection, and XPath ignore rules for an XPath selection.",
    )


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
