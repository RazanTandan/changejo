"""JSON documents (services/json_content.py) and the two JSON modes in process_content."""

import json
from typing import Any

import pytest

from app.db.models import ExtractionMode
from app.services.content import (
    JSON_EXTRACTOR_VERSION,
    JSONPATH_EXTRACTOR_VERSION,
    process_content,
)
from app.services.extraction_config import ExtractionConfig
from app.services.extraction_errors import (
    INVALID_EXPRESSION,
    INVALID_JSON,
    TOO_MANY_MATCHES,
    ExtractionError,
)
from app.services.fingerprint import content_hash
from app.services.json_content import (
    MAX_DEPTH,
    MAX_VALUES,
    canonical_json,
    compile_jsonpath,
    parse_json,
    select_json,
)

WHOLE = ExtractionConfig(ExtractionMode.JSON_FULL, None)

RELEASES = {
    "version": "2.4.1",
    "releases": [{"tag_name": "v2.4.1", "draft": False}, {"tag_name": "v2.4.0", "draft": False}],
    "items": [
        {"name": "Pen", "price": 3},
        {"name": "Lamp", "price": 25},
        {"name": "Mug", "price": 8.5},
    ],
}


def canonical(body: bytes | str) -> str:
    raw = body.encode() if isinstance(body, str) else body
    return canonical_json(parse_json(raw))


def refused(body: bytes) -> ExtractionError:
    with pytest.raises(ExtractionError) as info:
        parse_json(body)
    assert info.value.code == INVALID_JSON
    return info.value


def select(expression: str, document: Any = RELEASES, max_matches: int = 1000) -> list[Any]:
    return select_json(document, compile_jsonpath(expression), max_matches=max_matches)


def jsonpath(expression: str) -> ExtractionConfig:
    return ExtractionConfig(ExtractionMode.JSON_PATH, expression)


# --- canonical form -----------------------------------------------------------------


def test_canonical_form_sorts_keys_and_indents() -> None:
    assert canonical('{"b": 1, "a": {"d": [3, 1, 2], "c": null}}') == (
        '{\n  "a": {\n    "c": null,\n    "d": [\n      3,\n      1,\n      2\n    ]\n  },\n'
        '  "b": 1\n}'
    )


def test_canonical_form_sorts_keys_of_any_value() -> None:
    # Not only parsed values (which are already sorted): the text itself is canonical.
    assert canonical_json({"b": 1, "a": {"d": 2, "c": 3}}) == (
        '{\n  "a": {\n    "c": 3,\n    "d": 2\n  },\n  "b": 1\n}'
    )


def test_key_order_and_whitespace_do_not_matter() -> None:
    assert canonical('{"a":1,"b":[1,2]}') == canonical('{\n  "b" : [ 1 , 2 ],\n\t"a": 1 }')


def test_array_order_matters() -> None:
    assert canonical("[1, 2]") != canonical("[2, 1]")


def test_types_are_kept_apart() -> None:
    values = ["1", '"1"', "1.0", "true", "null", '"true"', "[]", "{}", '""']
    assert len({canonical(value) for value in values}) == len(values)


def test_keys_sort_by_code_point() -> None:
    assert canonical('{"b": 0, "B": 0, "a": 0, "é": 0, "_": 0}').split('"')[1::2] == [
        "B",
        "_",
        "a",
        "b",
        "é",
    ]


def test_numbers_are_exact() -> None:
    big = "123456789012345678901234567890"
    assert canonical(f"[{big}, -{big}]") == f"[\n  {big},\n  -{big}\n]"
    assert canonical("[0.1, 1e20, 1E-7, -0.0, 2.50]") == (
        "[\n  0.1,\n  1e+20,\n  1e-07,\n  -0.0,\n  2.5\n]"
    )


def test_non_ascii_text_is_kept_readable() -> None:
    assert canonical('{"name": "Café \\u00fc 日本 🙂"}') == '{\n  "name": "Café ü 日本 🙂"\n}'


@pytest.mark.parametrize(
    ("escaped", "why"),
    [
        ("\\u2028", "line separator"),
        ("\\u2029", "paragraph separator"),
        ("\\u0085", "C1 next-line control"),
        ("\\u007f", "delete"),
        ("\\u009f", "last C1 control"),
        ("\\ud800", "unpaired high surrogate"),
        ("\\udfff", "unpaired low surrogate"),
        ("\\u0000", "NUL (escaped by json itself)"),
        ("\\n", "newline (escaped by json itself)"),
    ],
)
def test_characters_that_would_break_lines_stay_escaped(escaped: str, why: str) -> None:
    text = canonical(f'["a{escaped}b"]')
    assert escaped in text, why
    assert text.count("\n") == 2  # only the array's own lines
    text.encode("utf-8")  # storable: no lone surrogates left in the text
    assert json.loads(text) == json.loads(f'["a{escaped}b"]')  # still the same value


def test_surrogate_pairs_become_the_character() -> None:
    assert canonical('["\\ud83d\\ude42"]') == '[\n  "🙂"\n]'


def test_byte_order_mark_and_utf16_are_read() -> None:
    assert canonical(b'\xef\xbb\xbf{"a": 1}') == '{\n  "a": 1\n}'
    assert canonical('{"a": 1}'.encode("utf-16")) == '{\n  "a": 1\n}'


@pytest.mark.parametrize("document", ['"just text"', "42", "null", "[]", "{}"])
def test_any_json_value_is_a_document(document: str) -> None:
    assert canonical(document) == document


# --- refused documents --------------------------------------------------------------


def test_invalid_json_says_where() -> None:
    error = refused(b'{\n  "a": 1,\n  "b": \n}')
    assert error.message == "The response is not valid JSON (Expecting value at line 4, column 1)"


@pytest.mark.parametrize("body", [b"", b"   ", b"<html>Hi</html>", b'{"a": 1} trailing', b"[1,]"])
def test_not_json_is_refused(body: bytes) -> None:
    assert "not valid JSON" in refused(body).message


def test_text_that_is_not_utf8_is_refused() -> None:
    assert "not UTF-8" in refused('{"a": "café"}'.encode("latin-1")).message


@pytest.mark.parametrize("constant", ["NaN", "Infinity", "-Infinity"])
def test_non_standard_constants_are_refused(constant: str) -> None:
    assert f"{constant} is not allowed" in refused(f"[{constant}]".encode()).message


@pytest.mark.parametrize("number", ["1e400", "-1e400", "1.5E+999"])
def test_numbers_too_large_for_a_double_are_refused(number: str) -> None:
    assert "too large" in refused(f"[{number}]".encode()).message


def test_integers_with_too_many_digits_are_refused() -> None:
    assert "number that is too long" in refused(b"[" + b"9" * 5000 + b"]").message


@pytest.mark.parametrize("body", [b'{"a": 1, "a": 1}', b'{"x": [{"b": 1, "c": 2, "b": 3}]}'])
def test_duplicate_keys_are_refused(body: bytes) -> None:
    assert "same key more than once" in refused(body).message


def nested(levels: int) -> bytes:
    return b"[" * levels + b"1" + b"]" * levels


def test_nesting_up_to_the_limit_is_allowed() -> None:
    assert parse_json(nested(MAX_DEPTH)) is not None
    assert parse_json(b'{"a":' * (MAX_DEPTH - 1) + b"[1]" + b"}" * (MAX_DEPTH - 1))


@pytest.mark.parametrize("levels", [MAX_DEPTH + 1, 900, 100_000])
def test_deeper_nesting_is_refused(levels: int) -> None:
    # 100 000 levels exceed Python's recursion limit inside the parser itself.
    assert f"more than {MAX_DEPTH} levels" in refused(nested(levels)).message


def test_value_count_is_limited() -> None:
    allowed = b"[" + b",".join([b"0"] * (MAX_VALUES - 1)) + b"]"  # the array is one value too
    assert len(parse_json(allowed)) == MAX_VALUES - 1
    too_many = b"[" + b",".join([b"0"] * MAX_VALUES) + b"]"
    assert f"more than {MAX_VALUES:,} values" in refused(too_many).message


def test_object_values_count_too() -> None:
    members = b",".join(b'"k%d": {}' % i for i in range(MAX_VALUES))
    assert "values" in refused(b"{" + members + b"}").message


# --- JSONPath -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ("$.version", ["2.4.1"]),
        ("$.releases[0].tag_name", ["v2.4.1"]),
        ("$.releases[-1].tag_name", ["v2.4.0"]),
        ("$.items[*].price", [3, 25, 8.5]),
        ("$.items[?@.price < 10].name", ["Pen", "Mug"]),
        ("$..price", [3, 25, 8.5]),
        ("$.items[1]", [{"name": "Lamp", "price": 25}]),
        ("$['version']", ["2.4.1"]),
        ("$.items[?length(@.name) == 3].name", ["Pen", "Mug"]),
        ("$.items[0:2].name", ["Pen", "Lamp"]),
        ("$", [RELEASES]),
    ],
)
def test_jsonpath_examples(expression: str, expected: list[Any]) -> None:
    assert select(expression) == expected


def test_object_members_come_in_key_order_whatever_the_response_order() -> None:
    first = parse_json(b'{"b": 2, "a": 1, "c": {"y": 4, "x": 3}}')
    second = parse_json(b'{"c": {"x": 3, "y": 4}, "a": 1, "b": 2}')
    for expression in ("$.*", "$..*", "$.c.*"):
        assert select(expression, first) == select(expression, second)
    assert select("$.*", first)[:2] == [1, 2]


def test_no_matches_is_an_empty_list() -> None:
    assert select("$.missing") == []
    assert select("$.items[?@.price > 100]") == []


def test_too_many_matches() -> None:
    document = {"a": list(range(11))}
    assert len(select("$.a[*]", document, max_matches=11)) == 11
    with pytest.raises(ExtractionError) as info:
        select("$.a[*]", document, max_matches=10)
    assert info.value.code == TOO_MANY_MATCHES
    assert "more than 10 values" in info.value.message


@pytest.mark.parametrize(
    ("expression", "message"),
    [
        ("$[", "unexpected end of query at character 3"),
        ("version", "unexpected 'version' at character 1"),
        ("$.a b", "unexpected 'b' at character 5"),
        ("$..", "expected a selector"),
        ("$.a[?foo(@)]", "unknown function 'foo'"),
    ],
)
def test_invalid_jsonpath_says_what_and_where(expression: str, message: str) -> None:
    with pytest.raises(ExtractionError) as info:
        compile_jsonpath(expression)
    assert info.value.code == INVALID_EXPRESSION
    assert info.value.message.startswith("This is not a valid JSONPath expression: ")
    assert message in info.value.message


@pytest.mark.parametrize("function", ["match", "search"])
def test_regular_expression_functions_are_refused(function: str) -> None:
    with pytest.raises(ExtractionError) as info:
        compile_jsonpath(f'$.items[?{function}(@.name, "P.*")]')
    assert info.value.code == INVALID_EXPRESSION
    assert f"unknown function '{function}'" in info.value.message
    assert "regular-expression functions are not supported" in info.value.message


@pytest.mark.parametrize(
    "function", ["length(@.name) > 1", "count(@.*) > 1", "value(@.price) == 3"]
)
def test_other_standard_functions_remain(function: str) -> None:
    assert select(f"$.items[?{function}]")


# --- the two modes in process_content ------------------------------------------------


def process(body: bytes, config: ExtractionConfig = WHOLE, max_chars: int = 100_000) -> Any:
    return process_content(body, "utf-8", config, max_chars=max_chars, max_matches=1000)


def test_whole_json_mode() -> None:
    content = process(b'{"b": [1, 2], "a": "x"}')
    assert content.text == '{\n  "a": "x",\n  "b": [\n    1,\n    2\n  ]\n}'
    assert content.content_hash == content_hash(content.text)
    assert content.extractor_version == JSON_EXTRACTOR_VERSION
    assert content.match_count is None
    assert content.title is None
    assert content.encoding == "utf-8"
    assert not content.truncated


def test_jsonpath_mode_writes_each_value_as_canonical_json() -> None:
    body = json.dumps(RELEASES).encode()
    content = process(body, jsonpath("$.items[?@.price < 10]"))
    assert content.text == (
        '{\n  "name": "Pen",\n  "price": 3\n}\n\n{\n  "name": "Mug",\n  "price": 8.5\n}'
    )
    assert content.match_count == 2
    assert content.extractor_version == JSONPATH_EXTRACTOR_VERSION


def test_jsonpath_mode_keeps_strings_quoted_and_empty_values_visible() -> None:
    content = process(b'{"a": ["", "1", 1, null]}', jsonpath("$.a[*]"))
    assert content.text == '""\n\n"1"\n\n1\n\nnull'
    assert content.match_count == 4


def test_jsonpath_mode_without_matches() -> None:
    content = process(b'{"a": 1}', jsonpath("$.b"))
    assert content.text == "" and content.match_count == 0


def test_json_text_is_not_normalized_like_page_text() -> None:
    # Page text collapses runs of spaces; inside JSON strings they are data.
    content = process(b'{"a": "x   y\\t z"}')
    assert content.text == '{\n  "a": "x   y\\t z"\n}'


def test_long_json_is_cut_at_a_line() -> None:
    body = json.dumps({"items": list(range(1000))}).encode()
    content = process(body, max_chars=200)
    assert content.truncated
    assert len(content.text) <= 200
    assert content.text.endswith(",")  # a whole line, then the cut
    assert content.full_length > 200


def test_a_bad_expression_is_reported_before_the_body() -> None:
    with pytest.raises(ExtractionError) as info:
        process(b"<html>not json</html>", jsonpath("$["))
    assert info.value.code == INVALID_EXPRESSION


@pytest.mark.parametrize("config", [WHOLE, ExtractionConfig(ExtractionMode.JSON_PATH, "$.a")])
def test_invalid_json_fails_in_both_modes(config: ExtractionConfig) -> None:
    with pytest.raises(ExtractionError) as info:
        process(b"<html>not json</html>", config)
    assert info.value.code == INVALID_JSON
