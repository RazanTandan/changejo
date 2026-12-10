import time

from app.services.extraction import extract_text
from app.services.normalization import normalize_text


def text_of(html: str | bytes, charset: str | None = None) -> str:
    body = html.encode("utf-8") if isinstance(html, str) else html
    return normalize_text(extract_text(body, charset).text)


def test_removes_non_content_elements() -> None:
    html = """<!DOCTYPE html><html><head><title>T</title><style>p{color:red}</style>
    <script>var secret = 1;</script><meta name="x" content="meta text"></head>
    <body><p>Visible</p>
    <script>alert("in body")</script><noscript>Enable JS</noscript>
    <template><p>Template text</p></template>
    <svg><text>Chart label</text></svg>
    <iframe>Frame fallback</iframe><object>Object fallback</object>
    <!-- a comment --></body></html>"""
    assert text_of(html) == "Visible"


def test_title_is_returned_separately_not_in_text() -> None:
    page = extract_text(
        b"<html><head><title>  Release\n  Notes </title></head><body>x</body></html>"
    )
    assert page.title == "Release Notes"
    assert "Release" not in normalize_text(page.text)


def test_svg_icon_title_is_not_the_page_title() -> None:
    icon_only = b"<html><body><svg><title>Close icon</title></svg><p>Hi</p></body></html>"
    assert extract_text(icon_only).title is None
    both = b"<body><svg><title>Icon</title></svg><title>Real page</title><p>x</p></body>"
    assert extract_text(both).title == "Real page"


def test_missing_title_is_none() -> None:
    assert extract_text(b"<p>x</p>").title is None


def test_inline_elements_stay_on_one_line_blocks_split_lines() -> None:
    html = """<body><h1>Changelog</h1><p>Read the <a href="#">docs</a> <strong>now</strong>.</p>
    <ul><li>First <em>item</em></li><li>Second</li></ul><div>Block<div>Nested</div></div></body>"""
    assert text_of(html).split("\n") == [
        "Changelog",
        "",
        "Read the docs now.",
        "",
        "First item",
        "",
        "Second",
        "",
        "Block",
        "Nested",
    ]


def test_line_breaks_and_tables() -> None:
    html = """<p>Line one<br>Line two</p>
    <table><tr><th>Version</th><th>Date</th></tr>
    <tr><td>2.1</td><td>2026-01-05</td></tr></table>"""
    lines = [line for line in text_of(html).split("\n") if line]
    assert lines == ["Line one", "Line two", "Version | Date", "2.1 | 2026-01-05"]


def test_pipe_characters_in_page_text_are_preserved() -> None:
    assert text_of("<p>A | B |</p>") == "A | B |"


def test_hidden_elements_are_removed_but_visible_ones_kept() -> None:
    html = """<body>
    <p hidden>Hidden attr</p>
    <p style="display: none">Display none</p>
    <p style="color:red; visibility:hidden">Visibility hidden</p>
    <p style="display:block">Shown block</p>
    <p hidden="until-found">Findable</p>
    <span aria-hidden="true">Decorative but visible</span>
    </body>"""
    lines = [line for line in text_of(html).split("\n") if line]
    assert lines == ["Shown block", "Findable", "Decorative but visible"]


def test_navigation_and_footer_are_kept() -> None:
    html = "<nav>Home Docs</nav><main><p>Body</p></main><footer>Updated 2026-01-01</footer>"
    assert [x for x in text_of(html).split("\n") if x] == [
        "Home Docs",
        "Body",
        "Updated 2026-01-01",
    ]


def test_entities_are_decoded_to_plain_text() -> None:
    # Escaped markup is page *text*; it must come out as text, never as markup.
    assert text_of("<p>&lt;script&gt;alert(1)&lt;/script&gt; &amp; &copy;</p>") == (
        "<script>alert(1)</script> & ©"
    )


def test_cdata_and_processing_instructions_are_ignored() -> None:
    assert text_of("<p>Text</p><![CDATA[ hidden cdata ]]><?php echo 1; ?>") == "Text"


def test_malformed_html_is_handled() -> None:
    assert (
        text_of("<p>Unclosed <b>bold <i>both</p><div>Next").split("\n")[0] == "Unclosed bold both"
    )


def test_empty_and_whitespace_bodies() -> None:
    assert text_of(b"") == ""
    assert text_of("<html><body>  \n  </body></html>") == ""


# --- character encodings -----------------------------------------------------


def test_header_charset_is_used() -> None:
    assert text_of("<p>café</p>".encode("latin-1"), "iso-8859-1") == "café"


def test_meta_charset_is_used_when_header_has_none() -> None:
    body = '<meta charset="windows-1252"><p>Price: 5 €</p>'.encode("cp1252")
    assert text_of(body) == "Price: 5 €"


def test_utf8_without_any_declaration() -> None:
    assert text_of("<p>नमस्ते 日本語 emoji 🚀</p>".encode()) == "नमस्ते 日本語 emoji 🚀"


def test_utf8_bom() -> None:
    assert text_of(b"\xef\xbb\xbf<p>bom</p>") == "bom"


def test_invalid_bytes_do_not_crash() -> None:
    result = text_of(b"<p>ok \xff\xfe\xfa broken</p>", "utf-8")
    assert result.startswith("ok") and result.endswith("broken")


def test_wrong_header_charset_falls_back() -> None:
    body = "<p>ünïcödé</p>".encode()
    assert text_of(body, "not-a-real-charset") == "ünïcödé"


# --- hostile input -------------------------------------------------------------


def test_deeply_nested_html_does_not_crash() -> None:
    html = "<div>" * 50_000 + "deep" + "</div>" * 50_000
    assert "deep" in text_of(html)


def test_entity_expansion_attack_is_not_expanded() -> None:
    # "Billion laughs": must not expand into gigabytes or hang.
    html = """<!DOCTYPE html [
      <!ENTITY a "aaaaaaaaaa">
      <!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">
      <!ENTITY c "&b;&b;&b;&b;&b;&b;&b;&b;&b;&b;">
      <!ENTITY d "&c;&c;&c;&c;&c;&c;&c;&c;&c;&c;">
    ]><html><body><p>&d;</p></body></html>"""
    started = time.monotonic()
    result = text_of(html)
    assert time.monotonic() - started < 2
    assert len(result) < 1000


def test_large_page_is_processed_in_linear_time() -> None:
    # Regression test: an earlier version mutated the tree and took >60 s for
    # 1 MB (quadratic). 5 MB, the default fetch limit, must stay fast.
    row = "<tr><td>Item</td><td>12.50</td></tr>"
    html = "<table>" + row * (5 * 1024 * 1024 // len(row)) + "</table>"
    started = time.monotonic()
    result = text_of(html)
    assert time.monotonic() - started < 15
    assert result.startswith("Item | 12.50")


def test_many_sibling_paragraphs_are_fast() -> None:
    html = "<body>" + "<p>Sentence number here.</p>" * 100_000 + "</body>"
    started = time.monotonic()
    assert text_of(html).count("Sentence number here.") == 100_000
    assert time.monotonic() - started < 10
