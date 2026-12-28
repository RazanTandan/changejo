"""Turn fetched HTML into readable text.

What is removed (never visible page text):
    script, style, noscript, template, svg, iframe, object, embed, and the
    <head> (except that <title> is returned separately as a name suggestion);
    elements with the ``hidden`` attribute or an inline ``display:none`` /
    ``visibility:hidden`` style; HTML comments.

What is deliberately kept: navigation, footers, headings, tables, lists, forms'
visible text. Removing those would be guesswork and could hide real changes.

Layout: block elements (p, div, li, h1, tr, ...) start new lines; inline
elements (a, span, strong, ...) stay within their line; table cells on one row
are separated by " | ". We do not try to compute CSS visibility beyond the
simple inline-style cases above: static HTML cannot tell us what a browser
would really show.

The output is raw text; ``normalization.normalize_text`` cleans it up.

The same rules render a single element selected by a CSS selector
(``render_tag_text``, BeautifulSoup tree) or by XPath (``render_lxml_text``,
lxml tree). Both trees come from the same lxml HTML parser fed the same way,
and a test checks that the two renderers agree.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass

from bs4 import BeautifulSoup, Tag, UnicodeDammit
from bs4.element import NavigableString, PageElement
from lxml import etree

# Bump when extraction rules change, so stored observations record which
# rules produced them.
EXTRACTOR_VERSION = "1"

REMOVED_TAGS = frozenset(
    {
        "head",
        "script",
        "style",
        "noscript",
        "template",
        "svg",
        "iframe",
        "object",
        "embed",
    }
)

BLOCK_TAGS = frozenset(
    {
        "address", "article", "aside", "blockquote", "body", "caption", "dd",
        "details", "dialog", "div", "dl", "dt", "fieldset", "figcaption", "figure",
        "footer", "form", "h1", "h2", "h3", "h4", "h5", "h6", "header", "hgroup",
        "hr", "html", "legend", "li", "main", "menu", "nav", "ol", "option", "p",
        "pre", "section", "summary", "table", "tbody", "tfoot", "thead", "tr", "ul",
    }
)  # fmt: skip
CELL_TAGS = frozenset({"td", "th"})

_HIDDEN_STYLE = re.compile(r"(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*hidden)\b", re.I)
_TITLE_MAX_CHARS = 200
_TITLE_CANDIDATES = 20


@dataclass(frozen=True)
class ExtractedPage:
    text: str  # raw (not yet normalized) readable text
    title: str | None  # <title>, whitespace-collapsed, for suggesting a monitor name
    encoding: str | None  # character encoding used to decode the bytes


def decode_html(body: bytes, header_charset: str | None) -> tuple[str, str | None]:
    """Bytes -> text. Order: HTTP header charset, <meta charset>, BOM, UTF-8,
    Windows-1252. Undecodable bytes become U+FFFD instead of failing."""
    known = [header_charset] if header_charset else []
    dammit = UnicodeDammit(body, known_definite_encodings=known, is_html=True)
    if dammit.unicode_markup is not None:
        return dammit.unicode_markup, dammit.original_encoding
    return body.decode("utf-8", errors="replace"), "utf-8"


def extract_text(body: bytes, header_charset: str | None = None) -> ExtractedPage:
    markup, encoding = decode_html(body, header_charset)
    soup = BeautifulSoup(markup, "lxml")
    return ExtractedPage(text=render_tag_text(soup), title=page_title(soup), encoding=encoding)


def parse_lxml(markup: str) -> etree._Element:
    """Parse decoded HTML into an lxml tree exactly as BeautifulSoup's "lxml"
    builder does (same parser, same options, whole string fed at once), so
    XPath sees the same document as the CSS and whole-page modes."""
    # huge_tree: lxml's tree builder otherwise silently drops everything nested
    # deeper than 256 elements, which BeautifulSoup keeps. The body is already
    # limited in size, and XPath runs in a time-limited worker process.
    parser = etree.HTMLParser(recover=True, huge_tree=True)
    try:
        parser.feed(markup)
        root = parser.close()
    except etree.XMLSyntaxError:  # nothing to parse (empty or whitespace-only page)
        root = None
    return root if root is not None else etree.Element("html")


class _Marker:
    """Layout text emitted by the walker (distinct from page text nodes)."""

    __slots__ = ("text",)

    def __init__(self, text: str) -> None:
        self.text = text


_NEWLINE = _Marker("\n")
_CELL_SEPARATOR = _Marker(" | ")


def render_tag_text(root: Tag, skip: frozenset[int] = frozenset()) -> str:
    """Readable text of ``root`` (a whole page or one element) and everything in it.

    Walk the tree once, in document order, writing text as we go.

    Linear time and an explicit stack (no recursion), so large or deeply
    nested hostile pages cannot make it slow or overflow the call stack.
    The tree is never modified. Elements whose ``id()`` is in ``skip`` (V3
    ignore rules) are left out with everything inside them, like hidden ones.
    """
    out: list[str] = []
    stack: list[PageElement | _Marker] = [root]
    while stack:
        item = stack.pop()
        if isinstance(item, _Marker):
            out.append(item.text)
            continue
        # Exact type check: plain text only. Subclasses such as Comment, CData,
        # Doctype, and processing instructions are not page text.
        if type(item) is NavigableString:
            out.append(str(item))
            continue
        if not isinstance(item, Tag):
            continue
        name = item.name
        if name in REMOVED_TAGS or _is_hidden(item) or (skip and id(item) in skip):
            continue  # skip the element and everything inside it
        if name == "br":
            out.append("\n")
            continue
        if name in BLOCK_TAGS:
            out.append("\n")
            stack.append(_NEWLINE)  # emitted after the children
        children: list[PageElement | _Marker] = []
        seen_cell = False
        for child in item.contents:
            if isinstance(child, Tag) and child.name in CELL_TAGS:
                # Separator only *between* cells of a row, so nothing needs stripping.
                if seen_cell:
                    children.append(_CELL_SEPARATOR)
                seen_cell = True
            children.append(child)
        stack.extend(reversed(children))
    return "".join(out)


def render_lxml_text(root: etree._Element, skip: frozenset[int] = frozenset()) -> str:
    """``render_tag_text`` for an lxml element: the same rules, the same output
    (``skip`` too: a skipped element's tail is text of its parent and is kept).

    lxml keeps text differently: an element's leading text is ``.text`` and
    the text after each child is that child's ``.tail`` (it belongs to the
    parent, so the root's own tail is never included). BeautifulSoup also
    collapses whitespace-only text outside <pre>/<textarea>; that is done
    here too, so both trees give the same text.
    """
    out: list[str] = []
    preserve = any(el.tag in _PRESERVE_WHITESPACE for el in (root, *root.iterancestors()))
    stack: list[tuple[etree._Element | str | _Marker, bool]] = [(root, preserve)]
    while stack:
        item, preserve = stack.pop()
        if isinstance(item, _Marker):
            out.append(item.text)
            continue
        if isinstance(item, str):
            out.append(item if preserve else _collapse_whitespace_only(item))
            continue
        name = item.tag
        if not isinstance(name, str):
            continue  # comment or processing instruction (its tail is pushed separately)
        if name in REMOVED_TAGS or _is_hidden_attributes(item.get("hidden"), item.get("style")):
            continue
        if skip and id(item) in skip:
            continue
        if name == "br":
            out.append("\n")
            continue
        if name in BLOCK_TAGS:
            out.append("\n")
            stack.append((_NEWLINE, preserve))
        inside = preserve or name in _PRESERVE_WHITESPACE
        children: list[tuple[etree._Element | str | _Marker, bool]] = []
        if item.text:
            children.append((item.text, inside))
        seen_cell = False
        for child in item:
            if isinstance(child.tag, str) and child.tag in CELL_TAGS:
                if seen_cell:
                    children.append((_CELL_SEPARATOR, inside))
                seen_cell = True
            children.append((child, inside))
            if child.tail:
                children.append((child.tail, inside))
        stack.extend(reversed(children))
    return "".join(out)


# As BeautifulSoup does when it builds its tree (BeautifulSoup.endData).
_PRESERVE_WHITESPACE = frozenset({"pre", "textarea"})
_ASCII_WHITESPACE = frozenset(" \n\t\f\r")


def _collapse_whitespace_only(text: str) -> str:
    if not all(ch in _ASCII_WHITESPACE for ch in text):
        return text
    return "\n" if "\n" in text else " "


def tag_is_shown(tag: Tag) -> bool:
    """False if ``tag`` or an element around it is removed or hidden, i.e. the
    whole-page text would not include it."""
    return not any(_is_removed(t) for t in _with_ancestors_bs4(tag))


def lxml_is_shown(element: etree._Element) -> bool:
    for el in (element, *element.iterancestors()):
        if el.tag in REMOVED_TAGS or _is_hidden_attributes(el.get("hidden"), el.get("style")):
            return False
    return True


def _with_ancestors_bs4(tag: Tag) -> Iterable[Tag]:
    yield tag
    yield from tag.parents


def _is_removed(tag: Tag) -> bool:
    return tag.name in REMOVED_TAGS or _is_hidden(tag)


def page_title(soup: BeautifulSoup) -> str | None:
    # The page's own <title>, not one inside an SVG/MathML drawing (those label
    # icons, e.g. "Close"). Only the first few candidates are checked, so a
    # hostile page with thousands of nested titles cannot make this slow.
    for tag in soup.find_all("title", limit=_TITLE_CANDIDATES):
        if isinstance(tag, Tag) and tag.find_parent(("svg", "math")) is None:
            title = " ".join(tag.get_text(" ").split())
            return title[:_TITLE_MAX_CHARS] or None
    return None


def lxml_page_title(root: etree._Element) -> str | None:
    """``page_title`` for an lxml tree."""
    for index, tag in enumerate(root.iter("title")):
        if index >= _TITLE_CANDIDATES:
            break
        if not any(a.tag in ("svg", "math") for a in tag.iterancestors()):
            title = " ".join(" ".join(tag.itertext()).split())
            return title[:_TITLE_MAX_CHARS] or None
    return None


def _is_hidden(tag: Tag) -> bool:
    hidden = tag.get("hidden")
    style = tag.get("style")
    return _is_hidden_attributes(
        None if hidden is None else str(hidden), style if isinstance(style, str) else None
    )


def _is_hidden_attributes(hidden: str | None, style: str | None) -> bool:
    if hidden is not None and hidden.lower() != "until-found":
        return True
    return style is not None and bool(_HIDDEN_STYLE.search(style))
