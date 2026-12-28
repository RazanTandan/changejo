"""Structural difference between two versions of a JSON monitor (V3).

Next to the line diff of the canonical JSON, a change of a JSON monitor lists
what changed in the data itself, by path:

    changed  $.version                "2.4.0" -> "2.5.0"
    added    $.features.new_dashboard true
    removed  $.deprecated_endpoint    (its old value)

This is a structural comparison of keys and values, not a judgement of what
a change means. It is deterministic: the same two versions always give the
same list, in document order (object keys sorted, arrays in their order).

- **Paths** are written like JSONPath: ``$.name`` for plain names,
  ``$['odd key']`` otherwise (escaped as in RFC 9535 normalized paths), and
  ``[0]`` for array positions. For a JSONPath monitor the selected values are
  compared as a list: ``$[0]`` is the first selected value.
- **Objects**: a key only in the old version is removed, only in the new one
  added; a key in both is compared inside.
- **Arrays keep their order.** Unchanged elements are matched in order, like
  lines in a text diff (``diff.matching_opcodes`` over each element's
  canonical JSON), so inserting one element reports one addition, not a
  change of every later position. A run of replaced elements of the same
  length is compared element by element; otherwise its old elements are
  removed and the new ones added. No IDs are assumed. Removed paths use the
  old version's positions; added and changed paths the new version's.
- **Values**: a different value or type is ``changed`` (``1``, ``1.0``,
  ``"1"`` and ``true`` all differ). An added or removed object or array is
  one entry, not one per value inside it.

Bounds: at most ``MAX_CHANGES`` entries are kept (the counts always cover
every change: "and N more"); values and paths are cut at ``MAX_VALUE_CHARS``
/ ``MAX_PATH_CHARS`` with "…"; arrays with more than ``MAX_COMPARE_ELEMENTS``
changed elements in the middle are not matched element by element
(``approximate``, as for long text diffs). Depth is bounded by the JSON
parser (64 levels).
"""

import json
import re
from dataclasses import dataclass
from typing import Any, Literal

from app.services.comparison import JSON_FORMAT
from app.services.diff import DiffResult, matching_opcodes, unified_text_diff
from app.services.extraction_errors import ExtractionError
from app.services.json_content import canonical_json, parse_json

MAX_CHANGES = 200
MAX_VALUE_CHARS = 200
MAX_PATH_CHARS = 300
MAX_COMPARE_ELEMENTS = 5_000
ELLIPSIS = "…"

Op = Literal["changed", "added", "removed"]

_PLAIN_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_ESCAPES = {
    "\b": "\\b",
    "\f": "\\f",
    "\n": "\\n",
    "\r": "\\r",
    "\t": "\\t",
    "'": "\\'",
    "\\": "\\\\",
}


@dataclass(frozen=True)
class JsonChange:
    op: Op
    path: str
    old: str | None  # canonical JSON, possibly cut; None for "added"
    new: str | None  # None for "removed"


@dataclass(frozen=True)
class JsonDiff:
    changes: tuple[JsonChange, ...]  # the first MAX_CHANGES, in document order
    added: int  # counts of all changes, also those not kept
    removed: int
    changed: int
    truncated: bool  # more changes than kept
    approximate: bool  # an array was too large to match element by element


def json_structural_diff(previous: str, current: str, *, as_list: bool) -> JsonDiff | None:
    """Compare two comparison texts of the ``json-1`` format.

    ``as_list``: the texts are JSONPath results (values separated by a blank
    line), compared as a list. None if a text is not complete JSON (it was cut
    at the size limit): the line diff then stands alone.
    """
    try:
        old, new = _load(previous, as_list), _load(current, as_list)
    except ExtractionError:
        return None
    walker = _Walker()
    walker.compare(old, new, "$")
    return JsonDiff(
        tuple(walker.kept),
        walker.counts["added"],
        walker.counts["removed"],
        walker.counts["changed"],
        walker.total > len(walker.kept),
        walker.approximate,
    )


def _load(text: str, as_list: bool) -> Any:
    if not as_list:
        return parse_json(text.encode())
    # Canonical JSON never contains a blank line (newlines in strings are
    # escaped), so a blank line always separates two values.
    return [parse_json(part.encode()) for part in text.split("\n\n")] if text else []


class _Walker:
    def __init__(self) -> None:
        self.kept: list[JsonChange] = []
        self.counts: dict[Op, int] = {"added": 0, "removed": 0, "changed": 0}
        self.total = 0
        self.approximate = False

    def compare(self, old: Any, new: Any, path: str) -> None:
        if isinstance(old, dict) and isinstance(new, dict):
            for key in sorted(old.keys() | new.keys()):
                inner = _member(path, key)
                if key not in new:
                    self.report("removed", inner, old[key], None)
                elif key not in old:
                    self.report("added", inner, None, new[key])
                else:
                    self.compare(old[key], new[key], inner)
        elif isinstance(old, list) and isinstance(new, list):
            self._compare_arrays(old, new, path)
        elif not _same_scalar(old, new):
            self.report("changed", path, old, new)

    def _compare_arrays(self, old: list[Any], new: list[Any], path: str) -> None:
        old_keys = [_key(item) for item in old]
        new_keys = [_key(item) for item in new]
        opcodes, approximate = matching_opcodes(old_keys, new_keys, MAX_COMPARE_ELEMENTS)
        self.approximate |= approximate
        for tag, i1, i2, j1, j2 in opcodes:
            if tag == "equal":
                continue
            if tag == "replace" and i2 - i1 == j2 - j1:
                for offset in range(i2 - i1):
                    self.compare(old[i1 + offset], new[j1 + offset], f"{path}[{j1 + offset}]")
                continue
            for i in range(i1, i2):
                self.report("removed", f"{path}[{i}]", old[i], None)
            for j in range(j1, j2):
                self.report("added", f"{path}[{j}]", None, new[j])

    def report(self, op: Op, path: str, old: Any, new: Any) -> None:
        self.counts[op] += 1
        self.total += 1
        if len(self.kept) < MAX_CHANGES:
            self.kept.append(
                JsonChange(
                    op,
                    _cut(path, MAX_PATH_CHARS),
                    None if op == "added" else _cut(canonical_json(old), MAX_VALUE_CHARS),
                    None if op == "removed" else _cut(canonical_json(new), MAX_VALUE_CHARS),
                )
            )


def _key(value: Any) -> str:
    # Compact canonical form for matching: equal exactly when the values are
    # equal as JSON (sorted keys; true, 1 and 1.0 differ), and written by the
    # fast C encoder (indented output is not).
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _same_scalar(a: Any, b: Any) -> bool:
    # type() first: in Python True == 1 == 1.0, in JSON they differ.
    return type(a) is type(b) and a == b


def _member(path: str, key: str) -> str:
    if _PLAIN_NAME.fullmatch(key):
        return f"{path}.{key}"
    escaped = "".join(_ESCAPES.get(ch, ch if ch >= " " else f"\\u{ord(ch):04x}") for ch in key)
    return f"{path}['{escaped}']"


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + ELLIPSIS


@dataclass(frozen=True)
class ChangeDiff:
    """Everything saved with a change event."""

    text: DiffResult  # the line diff of the comparison texts (every format)
    json: JsonDiff | None  # the structural diff (JSON monitors, if both texts are whole)


def change_diff(
    previous: str, current: str, *, comparison_format: str, as_list: bool
) -> ChangeDiff:
    """CPU work on two large texts: call via ``asyncio.to_thread``."""
    text = unified_text_diff(previous, current)
    structural = None
    if comparison_format == JSON_FORMAT:
        structural = json_structural_diff(previous, current, as_list=as_list)
    return ChangeDiff(text, structural)


def json_diff_payload(diff: JsonDiff) -> dict[str, Any]:
    """The stored form (``change_events.json_diff``)."""
    return {
        "changes": [{"op": c.op, "path": c.path, "old": c.old, "new": c.new} for c in diff.changes],
        "truncated": diff.truncated,
        "approximate": diff.approximate,
    }
