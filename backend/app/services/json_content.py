"""JSON documents: parse safely, select with JSONPath, write as canonical text.

Parsing (Python's standard ``json`` module). Refused, with a clear reason:
invalid JSON or text that is not UTF-8/16/32; ``NaN`` and ``Infinity``, and
numbers too large for a double (standard JSON has no such values); an object
with the same key twice (ambiguous: which value counts?); nesting deeper than
``MAX_DEPTH``; more than ``MAX_VALUES`` values in total. The bytes are read
as UTF-8 (UTF-16/32 are recognized too, as RFC 8259 allows); a charset in the
Content-Type is ignored, since JSON has no other encodings.

Object members are kept sorted by key: the order an API happens to list keys
in carries no meaning in JSON, so it never shows up as a change, neither in
the canonical text nor in the order of JSONPath results (``$.*``, ``$..x``).

Canonical text, so the same data always gives the same text: object keys
sorted by Unicode code point, arrays kept in their order, types kept (``1``,
``"1"``, ``1.0``, ``true`` and ``null`` all differ), two-space indentation.
Integers are exact at any size; other numbers are IEEE doubles written in
their shortest exact form. Non-ASCII text is kept as UTF-8, except characters
that would break lines or the display (U+2028, U+2029, C1 controls, unpaired
surrogates), which are written as ``\\uXXXX`` escapes: the same JSON value.

JSONPath: RFC 9535, as implemented by ``jsonpath-rfc9535`` 2.2.0 (pinned, so
the dialect cannot change by surprise). Its regular-expression functions
``match()`` and ``search()`` are removed; ``length()``, ``count()`` and
``value()`` remain. Results come in the order RFC 9535 defines (arrays in
their order; object members, which RFC 9535 leaves unordered, by key).
"""

import json
import re
from functools import cache
from typing import Any

import jsonpath_rfc9535 as jsonpath

from app.services.extraction_errors import (
    INVALID_EXPRESSION,
    INVALID_JSON,
    TOO_MANY_MATCHES,
    ExtractionError,
)

MAX_DEPTH = 64
MAX_VALUES = 100_000

# Characters that are valid inside JSON strings but would split lines in the
# saved text or diff, or are invisible controls. Written escaped instead.
_ESCAPE_IN_OUTPUT = re.compile("[\u007f-\u009f\u2028\u2029\ud800-\udfff]")


class _Refused(ValueError):
    """Raised from inside the parser's hooks."""


def parse_json(body: bytes) -> Any:
    """Bytes -> Python value (dict, list, str, int, float, bool, None)."""
    try:
        value = json.loads(
            body,
            object_pairs_hook=_object_without_duplicates,
            parse_constant=_no_constants,
            parse_float=_finite_float,
        )
    except _Refused as exc:
        raise ExtractionError(INVALID_JSON, f"The response is not usable JSON: {exc}") from None
    except json.JSONDecodeError as exc:
        raise ExtractionError(
            INVALID_JSON,
            f"The response is not valid JSON ({exc.msg} at line {exc.lineno}, column {exc.colno})",
        ) from None
    except UnicodeDecodeError:
        raise ExtractionError(
            INVALID_JSON, "The response is not valid JSON: it is not UTF-8 text"
        ) from None
    except RecursionError:
        raise _too_deep() from None
    except ValueError:  # e.g. an integer with more digits than Python converts
        raise ExtractionError(
            INVALID_JSON, "The response is not usable JSON: it contains a number that is too long"
        ) from None
    _check_size(value)
    return value


def canonical_json(value: Any) -> str:
    text = json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)
    return _ESCAPE_IN_OUTPUT.sub(lambda m: f"\\u{ord(m.group()):04x}", text)


def compile_jsonpath(expression: str) -> jsonpath.JSONPathQuery:
    try:
        return _environment().compile(expression)
    except jsonpath.JSONPathError as exc:
        raise ExtractionError(INVALID_EXPRESSION, _jsonpath_message(exc)) from None


def select_json(value: Any, query: jsonpath.JSONPathQuery, *, max_matches: int) -> list[Any]:
    """The values ``query`` (from ``compile_jsonpath``) selects, in RFC 9535 order."""
    matches: list[Any] = []
    try:
        for node in query.finditer(value):
            if len(matches) == max_matches:
                raise ExtractionError(
                    TOO_MANY_MATCHES,
                    f"The JSONPath matches more than {max_matches:,} values. "
                    "Make it more specific.",
                )
            matches.append(node.value)
    except jsonpath.JSONPathError as exc:
        raise ExtractionError(INVALID_EXPRESSION, _jsonpath_message(exc)) from None
    return matches


@cache
def _environment() -> jsonpath.JSONPathEnvironment:
    environment = jsonpath.JSONPathEnvironment()
    # No regular expressions in V2 (they need their own review): match() and
    # search() become "unknown function" errors.
    del environment.functions["match"]
    del environment.functions["search"]
    return environment


_REGEX_FUNCTIONS = ("unknown function 'match'", "unknown function 'search'")


def _jsonpath_message(exc: jsonpath.JSONPathError) -> str:
    reason = str(exc.args[0]) if exc.args else "syntax error"
    token = getattr(exc, "token", None)
    if isinstance(token, tuple) and len(token) > 1 and isinstance(token[1], int):
        reason += f" at character {token[1] + 1}"
    if reason.startswith(_REGEX_FUNCTIONS):
        reason += " (regular-expression functions are not supported)"
    return f"This is not a valid JSONPath expression: {reason}"


def _object_without_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise _Refused("an object has the same key more than once")
    # Keys are unique here, so sorting never compares the values.
    return dict(sorted(result.items(), key=lambda item: item[0]))


def _no_constants(name: str) -> Any:
    raise _Refused(f"{name} is not allowed in standard JSON")


def _finite_float(text: str) -> float:
    number = float(text)
    if number in (float("inf"), float("-inf")):
        raise _Refused("it contains a number too large to represent")
    return number


def _check_size(value: Any) -> None:
    """Depth and value count, without recursion (the structure may be hostile)."""
    stack: list[tuple[Any, int]] = [(value, 1)]
    count = 0
    while stack:
        item, depth = stack.pop()
        count += 1
        if count > MAX_VALUES:
            raise ExtractionError(
                INVALID_JSON,
                f"The JSON has more than {MAX_VALUES:,} values, more than ChangeJo monitors.",
            )
        if isinstance(item, dict | list):
            if depth > MAX_DEPTH:
                raise _too_deep()
            children = item.values() if isinstance(item, dict) else item
            stack.extend((child, depth + 1) for child in children)


def _too_deep() -> ExtractionError:
    return ExtractionError(
        INVALID_JSON,
        f"The JSON is nested more than {MAX_DEPTH} levels deep, which is not supported.",
    )
