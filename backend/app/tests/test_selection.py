"""CSS selector and XPath extraction (services/selection.py), without worker processes."""

import pickle

import pytest
from bs4 import BeautifulSoup
from lxml import etree

from app.db.models import ExtractionMode
from app.services.content import process_content
from app.services.extraction import (
    extract_text,
    parse_lxml,
    render_lxml_text,
    render_tag_text,
)
from app.services.extraction_config import ExtractionConfig
from app.services.extraction_errors import (
    INVALID_EXPRESSION,
    TOO_MANY_MATCHES,
    ExtractionError,
)
from app.services.normalization import normalize_text
from app.services.selection import XPATH_FUNCTIONS, compile_css, compile_xpath

CSS = ExtractionMode.HTML_CSS_SELECTOR
XPATH = ExtractionMode.HTML_XPATH

PAGE = b"""<!doctype html><html><head><title>Release notes</title>
<style>.x { color: red }</style></head><body>
<nav>Home | Docs</nav>
<main id="notes">
  <h2>Version 2.0</h2><p class="note">New <b>dashboard</b>.</p>
  <h2>Version 1.0</h2><p class="note">First release.</p>
  <script>var tracking = 1;</script>
  <table><tr><th>Plan</th><th>Price</th></tr><tr><td>Basic</td><td>$5</td></tr></table>
  <p class="note" hidden>Coming soon</p>
  <div style="display:none"><p class="note">Secret</p></div>
  <!-- build 1234 -->
</main>
<footer>Updated <time datetime="2026-12-27">today</time></footer>
</body></html>"""


def css(expression: str, body: bytes = PAGE, *, max_matches: int = 1000) -> tuple[str, int | None]:
    content = process_content(
        body, "utf-8", ExtractionConfig(CSS, expression), max_chars=100_000, max_matches=max_matches
    )
    return content.text, content.match_count


def xpath(
    expression: str, body: bytes = PAGE, *, max_matches: int = 1000
) -> tuple[str, int | None]:
    content = process_content(
        body,
        "utf-8",
        ExtractionConfig(XPATH, expression),
        max_chars=100_000,
        max_matches=max_matches,
    )
    return content.text, content.match_count


def error_of(extract: object, *args: str) -> ExtractionError:
    with pytest.raises(ExtractionError) as info:
        extract(*args)  # type: ignore[operator]
    return info.value


# --- CSS selectors -------------------------------------------------------------------


def test_css_returns_the_text_of_each_match_in_document_order() -> None:
    assert css("h2") == ("Version 2.0\n\nVersion 1.0", 2)
    # A selector list gives document order, not the order of the selectors.
    assert css("p.note, h2") == (
        "Version 2.0\n\nNew dashboard.\n\nVersion 1.0\n\nFirst release.",
        6,  # two of them are hidden: counted, but they contribute no text
    )


def test_css_uses_the_whole_page_text_rules_inside_a_match() -> None:
    text, count = css("main")
    assert count == 1
    assert "tracking" not in text  # script
    assert "Coming soon" not in text and "Secret" not in text  # hidden
    assert "build 1234" not in text  # comment
    assert "Plan | Price\n\nBasic | $5" in text  # rows and cells, as on the whole page
    assert "Home" not in text and "Updated" not in text  # outside the match


def test_css_matches_inside_hidden_or_removed_parts_give_no_text() -> None:
    assert css("div p.note") == ("", 1)
    assert css("script") == ("", 1)
    assert css("title") == ("", 1)  # <head> is never page text


def test_css_nested_matches_are_shown_once() -> None:
    body = b"<div class=box>outer<div class=box>inner</div></div><div class=box>last</div>"
    assert css(".box", body) == ("outer\ninner\n\nlast", 3)


def test_css_no_match_is_empty_with_zero_matches() -> None:
    assert css("#does-not-exist") == ("", 0)


def test_css_match_limit() -> None:
    assert css("h2", max_matches=2) == ("Version 2.0\n\nVersion 1.0", 2)  # at the limit
    error = error_of(lambda: css("h2", max_matches=1))
    assert error.code == TOO_MANY_MATCHES
    assert error.message == (
        "The CSS selector matches more than 1 parts of the page. Make it more specific."
    )


@pytest.mark.parametrize(
    ("selector", "position"),
    [("div[", "position 3"), ("a > > b", "position 4"), ("##x", "position 0")],
)
def test_css_syntax_errors_are_explained(selector: str, position: str) -> None:
    error = error_of(compile_css, selector)
    assert error.code == INVALID_EXPRESSION
    assert error.message.startswith("This is not a valid CSS selector: ")
    assert position in error.message


def test_css_unknown_pseudo_class_is_refused() -> None:
    error = error_of(compile_css, "p:nope")
    assert error.code == INVALID_EXPRESSION and ":nope" in error.message


def test_css_returns_the_page_title_and_version() -> None:
    content = process_content(
        PAGE, "utf-8", ExtractionConfig(CSS, "h2"), max_chars=1000, max_matches=10
    )
    assert content.title == "Release notes"
    assert content.extractor_version == "css-1"


# --- XPath -----------------------------------------------------------------------------


def test_xpath_elements_are_rendered_like_css_matches() -> None:
    assert xpath("//h2") == css("h2")
    assert xpath("//main") == css("main")
    assert xpath("//p[@class='note']") == css("p.note")
    assert xpath("//*[@class='box']", b"<div class=box>a<div class=box>b</div></div>") == (
        "a\nb",
        2,
    )


def test_xpath_text_attributes_and_comments() -> None:
    assert xpath("//td/text()") == ("Basic\n\n$5", 2)
    assert xpath("//time/@datetime") == ("2026-12-27", 1)
    assert xpath("//main/comment()") == ("build 1234", 1)


@pytest.mark.parametrize(
    ("expression", "value"),
    [
        ("count(//h2)", "2"),
        ("string(//h2)", "Version 2.0"),
        ("count(//h2) > 1", "true"),
        ("boolean(//nope)", "false"),
        ("5 div 2", "2.5"),
        ("1 div 0", "Infinity"),
        ("-1 div 0", "-Infinity"),
        ("0 div 0", "NaN"),
        ("-0", "0"),
        ("string(//nope)", ""),
    ],
)
def test_xpath_single_values(expression: str, value: str) -> None:
    assert xpath(expression) == (value, 1)


def test_xpath_union_is_in_document_order() -> None:
    assert xpath("//footer | //h2")[0] == "Version 2.0\n\nVersion 1.0\n\nUpdated today"


def test_xpath_no_match_and_match_limit() -> None:
    assert xpath("//article") == ("", 0)
    assert error_of(lambda: xpath("//h2", max_matches=1)).code == TOO_MANY_MATCHES


def test_xpath_on_an_empty_page() -> None:
    assert xpath("count(//p)", b"") == ("0", 1)
    assert xpath("//p", b"   ") == ("", 0)


def test_xpath_returns_the_page_title_and_version() -> None:
    content = process_content(
        PAGE, "utf-8", ExtractionConfig(XPATH, "//h2"), max_chars=1000, max_matches=10
    )
    assert content.title == "Release notes"
    assert content.extractor_version == "xpath-1"


@pytest.mark.parametrize(
    ("expression", "message"),
    [
        ("//p[", "not a valid XPath 1.0 expression"),
        ("foo()", "“foo()” is not an XPath 1.0 function"),
        ("document('file:///etc/passwd')", "“document()” is not an XPath 1.0 function"),
        ("//p[matches(., 'a')]", "“matches()” is not an XPath 1.0 function"),
        ("re:test(., 'a')", "Namespace prefixes such as “re:”"),
        ("//svg:rect", "Namespace prefixes such as “svg:”"),
        ("$secret", "Variables ($name) are not supported"),
        ("//p[. = $x]", "Variables ($name) are not supported"),
    ],
)
def test_xpath_refused_before_running(expression: str, message: str) -> None:
    error = error_of(compile_xpath, expression)
    assert error.code == INVALID_EXPRESSION
    assert message in error.message


@pytest.mark.parametrize(
    "expression",
    [
        "concat('$', 'foo()', \"a:b\")",  # inside string literals
        "//div[1 div (2)]",  # operator names before "("
        "//p[position() mod (2) = 0 and (true()) or (false())]",
        "ancestor-or-self::node()",  # axis "::" is not a namespace prefix
        "//processing-instruction('x') | //comment() | //text() | //node()",
        "count (//p)",  # space before "("
        "//local-name",  # an element called like a function, without a call
    ],
)
def test_xpath_valid_expressions_pass_the_static_check(expression: str) -> None:
    compile_xpath(expression)


def test_every_allowed_xpath_function_exists_in_libxml2() -> None:
    # The allowlist must not name a function that the engine would reject.
    doc = etree.fromstring("<html/>").getroottree()
    for name in sorted(XPATH_FUNCTIONS):
        try:
            etree.XPath(f"{name}()")(doc)
        except etree.XPathEvalError as exc:
            assert "Unregistered function" not in str(exc), name


def test_libxml2_itself_has_no_document_or_regex_functions() -> None:
    # Second layer behind the static check: with regexp=False and no
    # extensions, these are unknown to the engine too.
    doc = etree.fromstring("<html/>").getroottree()
    for expression in ("document('x')", "matches('a', 'a')"):
        with pytest.raises(etree.XPathEvalError, match="Unregistered function"):
            etree.XPath(expression, regexp=False)(doc)


def test_xpath_evaluation_errors_are_invalid_expression() -> None:
    error = error_of(lambda: xpath("substring()"))
    assert error.code == INVALID_EXPRESSION
    assert error.message == (
        "The XPath expression could not be evaluated (Invalid number of arguments)"
    )


# --- one renderer, two trees -------------------------------------------------------

PARITY_PAGES = [
    PAGE,
    b"<p>One<br>two<br/>three</p><pre>  keep   spaces </pre>",
    b"<table><tr><td>a</td> <td>b</td>\n<td>c</td></tr><tr><th>x</th></tr></table>",
    b"<div>text <span>inline</span> tail <b>bold</b>after</div>text after div",
    b"stray text before html<html><body><p>inside</body></html>",
    b"<P CLASS=Up>Upper case <B>tags</B></P><Div HIDDEN>gone</Div>",
    b"<p>unclosed<p>second<li>item<li>item 2<div>block",
    b"<p>&amp; &lt;tag&gt; &nbsp;non-breaking &#169; &unknown;</p>",
    b"<template><p>template</p></template><noscript>no js</noscript><p>shown</p>",
    b"<details hidden=until-found><p>findable</p></details>",
    b"<p style='display: none'>a</p><p style='color:red;visibility:hidden'>b</p><p style=x>c</p>",
    b"<svg><title>icon</title><text>svg text</text></svg><math><mi>x</mi></math><p>after</p>",
    b"<ul><li>one<ul><li>nested</li></ul></li><li>two</li></ul>",
    b"<p><!-- comment --><?pi stuff?>visible<![CDATA[cdata]]></p>",
    b"<html><head><title>T</title><meta charset=utf-8></head><body>\xc3\xa9t\xc3\xa9</body>",
    "<p>Ünïcödé — ✓ 日本語</p>".encode(),
    b"",
    # Deeper than lxml's default limit (256), which would silently drop "deep".
    b"<div>" * 300 + b"deep" + b"</div>" * 300,
    # Whitespace-only text, which BeautifulSoup collapses outside <pre>/<textarea>.
    b"<span>a</span>\n\n\n<span>b</span>   <span>c</span>\t\r\n<i>d</i>",
    b"<pre>\n\n  <b>x</b>\n\n  <span> </span></pre><textarea>  \n\n </textarea>",
    b"<pre><div>\n\n<p>\n\n</p></div></pre>after\n\n\n<b>x</b>",
    "<p>a<span>\u00a0\u00a0</span>b <span>\u2003</span> c</p>".encode(),
]


@pytest.mark.parametrize("body", PARITY_PAGES)
def test_lxml_renderer_matches_the_whole_page_renderer(body: bytes) -> None:
    whole_page = extract_text(body, "utf-8")
    soup = BeautifulSoup(body.decode("utf-8", errors="replace"), "lxml")
    root = parse_lxml(body.decode("utf-8", errors="replace"))
    if body:  # an empty page has no tree in lxml; both texts normalize to ""
        assert render_lxml_text(root) == render_tag_text(soup)
    assert normalize_text(render_lxml_text(root)) == normalize_text(whole_page.text)


@pytest.mark.parametrize("body", PARITY_PAGES)
def test_css_and_xpath_agree_for_every_element_name(body: bytes) -> None:
    # The two modes parse the same tree and apply the same rules, so selecting
    # elements by name must give the same text and count in both.
    names = {el.name for el in BeautifulSoup(body, "lxml").find_all(True)}
    for name in sorted(names):
        if not name.isalnum():
            continue
        if b"<template" in body:  # see the test below: only the counts differ
            assert xpath(f"//{name}", body)[0] == css(name, body)[0], name
        else:
            assert xpath(f"//{name}", body) == css(name, body), name


def test_template_contents_count_only_for_xpath() -> None:
    # Following the HTML standard, CSS selectors never match inside <template>
    # (its content is inert). XPath sees those elements. Neither shows their text.
    body = b"<template><p>later</p></template><p>now</p>"
    assert css("p", body) == ("now", 1)
    assert xpath("//p", body) == ("now", 2)


def test_extraction_error_survives_pickling() -> None:
    # It comes back from worker processes.
    data = pickle.dumps(ExtractionError(TOO_MANY_MATCHES, "Too many"))
    error = pickle.loads(data)  # noqa: S301 (our own bytes, made just above)
    assert (error.code, error.message) == (TOO_MANY_MATCHES, "Too many")
