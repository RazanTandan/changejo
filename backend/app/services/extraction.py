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
"""

import re
from dataclasses import dataclass

from bs4 import BeautifulSoup, Tag, UnicodeDammit
from bs4.element import NavigableString, PageElement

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
    return ExtractedPage(text=_render_text(soup), title=_title(soup), encoding=encoding)


class _Marker:
    """Layout text emitted by the walker (distinct from page text nodes)."""

    __slots__ = ("text",)

    def __init__(self, text: str) -> None:
        self.text = text


_NEWLINE = _Marker("\n")
_CELL_SEPARATOR = _Marker(" | ")


def _render_text(soup: BeautifulSoup) -> str:
    """Walk the tree once, in document order, writing text as we go.

    Linear time and an explicit stack (no recursion), so large or deeply
    nested hostile pages cannot make it slow or overflow the call stack.
    The tree is never modified.
    """
    out: list[str] = []
    stack: list[PageElement | _Marker] = [soup]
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
        if name in REMOVED_TAGS or _is_hidden(item):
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


def _title(soup: BeautifulSoup) -> str | None:
    # The page's own <title>, not one inside an SVG/MathML drawing (those label
    # icons, e.g. "Close"). Only the first few candidates are checked, so a
    # hostile page with thousands of nested titles cannot make this slow.
    for tag in soup.find_all("title", limit=_TITLE_CANDIDATES):
        if isinstance(tag, Tag) and tag.find_parent(("svg", "math")) is None:
            title = " ".join(tag.get_text(" ").split())
            return title[:_TITLE_MAX_CHARS] or None
    return None


def _is_hidden(tag: Tag) -> bool:
    hidden = tag.get("hidden")
    if hidden is not None and str(hidden).lower() != "until-found":
        return True
    style = tag.get("style")
    return isinstance(style, str) and bool(_HIDDEN_STYLE.search(style))
