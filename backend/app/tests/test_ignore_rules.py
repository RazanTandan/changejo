"""V3 ignore rules: what they remove, count and refuse (pipeline and validation).

Checks, the API and the preview are tested in test_ignore_rules_api.py.
"""

from typing import Any

import pytest

from app.db.models import ExtractionMode
from app.services import selection
from app.services.content import PageContent, process_content, process_html
from app.services.errors import ValidationFailedError
from app.services.extraction_config import ExtractionConfig
from app.services.extraction_errors import ExtractionError
from app.services.fingerprint import content_hash
from app.services.ignore_rules import MAX_RULES, IgnoreRule, validate_rules

FULL = ExtractionConfig()
CSS = ExtractionMode.HTML_CSS_SELECTOR
XPATH = ExtractionMode.HTML_XPATH

PAGE = b"""<html><head><title>Shop</title><style>.date{}</style></head><body>
<main>
  <h1>Running shoes</h1>
  <p>Price: 89.99 EUR</p>
  <p class="date">Updated 28 Dec 2026, 10:41</p>
  <div class="ad"><p>Buy now!</p></div>
  <p>In stock: 3</p>
</main>
<footer><p class="date">Page built 10:41:07</p></footer>
<p class="date" hidden>Hidden 10:41</p>
<script>var date = "10:41";</script>
</body></html>"""

WHOLE_TEXT = (
    "Running shoes\n\nPrice: 89.99 EUR\n\nUpdated 28 Dec 2026, 10:41\n\nBuy now!\n\n"
    "In stock: 3\n\nPage built 10:41:07"
)
WITHOUT_DATES = "Running shoes\n\nPrice: 89.99 EUR\n\nBuy now!\n\nIn stock: 3"


def css(expression: str) -> IgnoreRule:
    return IgnoreRule("css", expression)


def xpath(expression: str) -> IgnoreRule:
    return IgnoreRule("xpath", expression)


def jsonpath(expression: str) -> IgnoreRule:
    return IgnoreRule("jsonpath", expression)


def run(
    config: ExtractionConfig, *rules: IgnoreRule, body: bytes = PAGE, max_matches: int = 1000
) -> PageContent:
    return process_content(
        body, "utf-8", config, max_chars=500_000, max_matches=max_matches, rules=rules
    )


# --- HTML -------------------------------------------------------------------------


def test_without_rules_the_compared_text_is_the_extracted_text() -> None:
    content = run(FULL)
    assert content.text == content.comparison_text == WHOLE_TEXT
    assert content.ignore_counts == ()


def test_a_rule_removes_its_elements_from_the_compared_text_only() -> None:
    content = run(FULL, css(".date"))
    # The extracted text is exactly what the whole page gives without rules.
    assert content.text == process_html(PAGE, "utf-8", max_chars=500_000).text == WHOLE_TEXT
    assert content.comparison_text == WITHOUT_DATES
    assert content.content_hash == content_hash(content.comparison_text)
    # Two shown matches; the hidden one was never part of the text, so it is
    # not counted as removed.
    assert content.ignore_counts == (2,)


@pytest.mark.parametrize(
    "rule",
    [css("p.date"), xpath("//p[@class='date']"), xpath("//*[contains(@class, 'date')]")],
)
def test_css_and_xpath_rules_remove_the_same_elements(rule: IgnoreRule) -> None:
    for config in (FULL, ExtractionConfig(CSS, "main"), ExtractionConfig(XPATH, "//main")):
        content = run(config, rule)
        assert "Updated" not in content.comparison_text, config
        assert "Price: 89.99 EUR" in content.comparison_text


@pytest.mark.parametrize("rule", [xpath("//p[@class='date']"), css(".date")])
def test_hidden_matches_are_not_counted_on_an_xpath_selection(rule: IgnoreRule) -> None:
    # The XPath selection is rendered from the lxml tree: the hidden date is
    # not part of its text, so the rule does not count it as removed.
    content = run(ExtractionConfig(XPATH, "//body"), rule)
    assert content.text == WHOLE_TEXT
    assert content.comparison_text == WITHOUT_DATES
    assert content.ignore_counts == (2,)


def test_rules_only_remove_inside_the_watched_part() -> None:
    content = run(ExtractionConfig(CSS, "main"), css(".date"), css("footer"))
    assert content.text == WHOLE_TEXT.removesuffix("\n\nPage built 10:41:07")
    assert content.comparison_text == WITHOUT_DATES
    # The footer and its date are outside the selection: not counted.
    assert content.ignore_counts == (1, 0)


def test_a_rule_matching_an_element_around_the_selection_removes_nothing() -> None:
    content = run(ExtractionConfig(CSS, "h1"), css("main"))
    assert content.comparison_text == content.text == "Running shoes"
    assert content.ignore_counts == (0,)


def test_a_rule_matching_a_selected_element_removes_that_part() -> None:
    content = run(ExtractionConfig(CSS, "main p"), css(".date"))
    assert content.text.split("\n\n") == [
        "Price: 89.99 EUR",
        "Updated 28 Dec 2026, 10:41",
        "Buy now!",
        "In stock: 3",
    ]
    assert content.comparison_text.split("\n\n") == ["Price: 89.99 EUR", "Buy now!", "In stock: 3"]


def test_overlapping_rules_each_count_what_they_match() -> None:
    content = run(FULL, css(".ad"), css(".ad p"), xpath("//div[@class='ad']//p"))
    assert content.ignore_counts == (1, 1, 1)
    assert "Buy now!" not in content.comparison_text


def test_the_order_of_rules_does_not_change_the_result() -> None:
    rules = [css(".ad"), xpath("//footer"), css("h1")]
    forward = run(FULL, *rules)
    backward = run(FULL, *reversed(rules))
    assert forward.comparison_text == backward.comparison_text
    assert forward.ignore_counts == tuple(reversed(backward.ignore_counts))


def test_numbers_dates_and_order_outside_the_rules_are_kept() -> None:
    content = run(FULL, css(".ad"))
    assert content.comparison_text == WHOLE_TEXT.replace("Buy now!\n\n", "")


def test_text_after_a_removed_element_is_kept() -> None:
    body = b"<p>Total: <span class='n'>5</span> items, <b>ok</b></p>"
    for config in (FULL, ExtractionConfig(XPATH, "//p"), ExtractionConfig(CSS, "p")):
        content = run(config, css(".n"), body=body)
        assert content.comparison_text == "Total: items, ok", config
        content = run(config, xpath("//span"), body=body)
        assert content.comparison_text == "Total: items, ok", config


def test_rules_that_remove_everything_leave_an_empty_compared_text() -> None:
    content = run(ExtractionConfig(CSS, "main"), css("main"))
    assert content.text and content.comparison_text == ""
    assert content.ignore_counts == (1,)


def test_rules_run_on_a_single_xpath_value_but_remove_nothing() -> None:
    content = run(ExtractionConfig(XPATH, "count(//p)"), css(".date"))
    assert content.text == content.comparison_text == "6"
    assert content.ignore_counts == (0,)
    with pytest.raises(ExtractionError) as caught:
        run(ExtractionConfig(XPATH, "count(//p)"), xpath("string(//h1)"))
    assert caught.value.code == "invalid_expression"


@pytest.mark.parametrize(
    "expression",
    ["//p/text()", "//p/@class", "count(//p)", "string(//h1)", "//comment()", "1 = 1"],
)
def test_an_xpath_rule_must_select_elements(expression: str) -> None:
    body = PAGE.replace(b"<main>", b"<main><!-- note -->")
    with pytest.raises(ExtractionError) as caught:
        run(FULL, css("h1"), xpath(expression), body=body)
    assert caught.value.code == "invalid_expression"
    assert caught.value.message.startswith("Ignore rule 2: an XPath ignore rule must select")


def test_a_rule_matching_too_much_is_refused() -> None:
    with pytest.raises(ExtractionError) as caught:
        run(FULL, css("h1"), css("p"), max_matches=3)
    assert caught.value.code == "too_many_matches"
    assert caught.value.message.startswith("Ignore rule 2 matches more than 3")


def test_mixed_rules_fail_if_the_two_trees_ever_disagree(monkeypatch: pytest.MonkeyPatch) -> None:
    original = selection.ParsedPage.lxml_elements.func  # type: ignore[attr-defined]

    def shifted(self: selection.ParsedPage) -> list[Any]:
        elements = original(self)
        return [elements[0], *elements[2:], elements[1]]  # same length, other order

    monkeypatch.setattr(selection.ParsedPage, "lxml_elements", property(shifted))
    with pytest.raises(ExtractionError) as caught:
        run(FULL, xpath("//h1"))
    assert caught.value.code == "extraction_failed"
    # Rules of the tree in use need no carrying over and still work.
    assert run(FULL, css("h1")).ignore_counts == (1,)


@pytest.mark.parametrize("kind", ["css", "xpath"])
def test_mixed_rules_fail_if_the_trees_have_different_elements(
    monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    name = "soup_elements" if kind == "xpath" else "lxml_elements"
    original = getattr(selection.ParsedPage, name).func

    def shorter(self: selection.ParsedPage) -> list[Any]:
        return list(original(self))[:-1]

    monkeypatch.setattr(selection.ParsedPage, name, property(shorter))
    config = FULL if kind == "xpath" else ExtractionConfig(XPATH, "//main")
    with pytest.raises(ExtractionError) as caught:
        run(config, IgnoreRule(kind, "h1" if kind == "css" else "//h1"))  # type: ignore[arg-type]
    assert caught.value.code == "extraction_failed"


def test_the_two_trees_agree_on_a_messy_page() -> None:
    body = (
        b"<table><tr><td>a<td>b</table><p>unclosed<div><span>x</p><br/><li>y"
        b"<svg><title>t</title></svg><p class=z>z</p><p>tail</p>"
    )
    for rule in (css(".z"), xpath("//p[@class='z']")):
        for config in (FULL, ExtractionConfig(CSS, "body"), ExtractionConfig(XPATH, "//body")):
            content = run(config, rule, body=body)
            assert content.ignore_counts == (1,)
            assert "z" not in content.comparison_text.split("\n")


# --- JSON -------------------------------------------------------------------------

DOC = b"""{"product": {"name": "Shoe", "price": 89.99, "updated": "2026-12-28T10:41:00Z",
  "stock": [{"size": 42, "count": 3, "seen": 1}, {"size": 43, "count": 0, "seen": 2},
            {"size": 44, "count": 1, "seen": 3}]},
  "meta": {"request_id": "abc", "server": "eu-1"}}"""
JSON_FULL = ExtractionConfig(ExtractionMode.JSON_FULL)


def json_run(config: ExtractionConfig, *rules: IgnoreRule) -> PageContent:
    return run(config, *rules, body=DOC)


def test_a_json_rule_removes_object_members() -> None:
    content = json_run(JSON_FULL, jsonpath("$.meta.request_id"), jsonpath("$..updated"))
    assert '"request_id"' in content.text and '"updated"' in content.text
    assert '"request_id"' not in content.comparison_text
    assert '"updated"' not in content.comparison_text
    assert '"server": "eu-1"' in content.comparison_text
    assert content.ignore_counts == (1, 1)


def test_a_json_rule_removes_array_elements_keeping_the_order() -> None:
    content = json_run(
        ExtractionConfig(ExtractionMode.JSON_PATH, "$.product.stock"),
        jsonpath("$.product.stock[0]"),
        jsonpath("$.product.stock[2]"),
    )
    # Both removed by their original position: removing [0] does not make the
    # second rule remove what was [3].
    assert content.comparison_text == (
        '[\n  {\n    "count": 0,\n    "seen": 2,\n    "size": 43\n  }\n]'
    )
    assert content.ignore_counts == (1, 1)


def test_removing_every_member_keeps_the_parent() -> None:
    content = json_run(JSON_FULL, jsonpath("$.meta.*"))
    assert '"meta": {}' in content.comparison_text
    assert content.ignore_counts == (2,)


def test_a_json_rule_on_every_array_element_field() -> None:
    content = json_run(JSON_FULL, jsonpath("$.product.stock[*].seen"))
    assert '"seen"' not in content.comparison_text
    assert content.comparison_text.count('"size"') == 3
    assert content.ignore_counts == (3,)


def test_json_rules_only_remove_inside_the_selected_values() -> None:
    config = ExtractionConfig(ExtractionMode.JSON_PATH, "$.product.stock[*]")
    content = json_run(config, jsonpath("$..seen"), jsonpath("$.meta"), jsonpath("$"))
    assert content.match_count == 3
    assert '"seen"' not in content.comparison_text
    # $.meta is outside the selection, and $ is around it: nothing removed.
    assert content.ignore_counts == (3, 0, 0)


def test_a_json_rule_matching_a_selected_value_removes_it() -> None:
    config = ExtractionConfig(ExtractionMode.JSON_PATH, "$.product.stock[*]")
    content = json_run(config, jsonpath("$.product.stock[?@.count == 0]"))
    assert content.text.count('"size"') == 3
    assert content.comparison_text.count('"size"') == 2
    assert '"size": 43' not in content.comparison_text


def test_a_json_rule_matching_everything_leaves_nothing() -> None:
    content = json_run(JSON_FULL, jsonpath("$"))
    assert content.text and content.comparison_text == ""


def test_overlapping_json_rules_each_count() -> None:
    content = json_run(JSON_FULL, jsonpath("$.meta"), jsonpath("$.meta.server"))
    assert content.ignore_counts == (1, 1)
    assert '"meta"' not in content.comparison_text


def test_json_types_and_values_outside_the_rules_are_kept() -> None:
    content = json_run(JSON_FULL, jsonpath("$.meta"))
    assert '"price": 89.99' in content.comparison_text
    assert '"size": 42' in content.comparison_text


def test_a_json_rule_matching_too_much_is_refused() -> None:
    with pytest.raises(ExtractionError) as caught:
        run(JSON_FULL, jsonpath("$..*"), body=DOC, max_matches=5)
    assert caught.value.code == "too_many_matches"
    assert caught.value.message.startswith("Ignore rule 1 matches more than 5")


# --- validation -------------------------------------------------------------------


def test_rules_are_checked_when_saved() -> None:
    assert validate_rules(ExtractionMode.HTML_FULL_PAGE, [css(".a"), xpath("//b")]) == (
        css(".a"),
        xpath("//b"),
    )
    assert validate_rules(ExtractionMode.JSON_PATH, [jsonpath("$.a")]) == (jsonpath("$.a"),)


@pytest.mark.parametrize(
    ("mode", "rules", "message"),
    [
        (ExtractionMode.HTML_FULL_PAGE, [jsonpath("$.a")], "Ignore rule 1 is a JSONPath"),
        (ExtractionMode.JSON_FULL, [css(".a")], "Ignore rule 1 is a CSS selector"),
        (ExtractionMode.JSON_PATH, [jsonpath("$.a"), xpath("//a")], "Ignore rule 2 is a XPath"),
        (ExtractionMode.HTML_FULL_PAGE, [css(".a"), css(".a")], "same as an earlier rule"),
        (ExtractionMode.HTML_FULL_PAGE, [css("p["), css(".a")], "Ignore rule 1: This is not a"),
        (ExtractionMode.HTML_XPATH, [xpath("//p[")], "Ignore rule 1: This is not a valid"),
        (ExtractionMode.HTML_XPATH, [xpath("//p[ext:x()]")], "Ignore rule 1: Namespace"),
        (ExtractionMode.HTML_XPATH, [xpath("//p[foo()]")], "not an XPath 1.0 function"),
        (ExtractionMode.JSON_FULL, [jsonpath("$[?match(@, 'a')]")], "regular-expression"),
        (ExtractionMode.HTML_FULL_PAGE, [css(f".a{i}") for i in range(MAX_RULES + 1)], "at most"),
    ],
)
def test_invalid_rules_are_refused(
    mode: ExtractionMode, rules: list[IgnoreRule], message: str
) -> None:
    with pytest.raises(ValidationFailedError) as caught:
        validate_rules(mode, rules)
    assert message in str(caught.value)


def test_twenty_rules_are_allowed() -> None:
    rules = [css(f".a{i}") for i in range(MAX_RULES)]
    assert len(validate_rules(ExtractionMode.HTML_FULL_PAGE, rules)) == MAX_RULES
