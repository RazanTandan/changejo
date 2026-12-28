"""Readable line-by-line difference between two versions of a page's text.

The output is a standard unified diff (the format used by ``git diff``):
lines starting with "-" were removed, "+" were added, and " " are unchanged
context shown around each change.

Bounded work: Python's ``difflib`` matcher can take tens of seconds on
hostile input (many repeated lines), and pages are untrusted. So:

1. Lines that are identical at the start and end of both versions are set
   aside first (linear time). Real page edits are usually local, so the part
   left to compare is normally small.
2. That changed middle is compared with ``difflib.SequenceMatcher`` only if it
   has at most ``max_compare_lines`` lines on each side. Otherwise the whole
   middle is reported as replaced: still a correct diff (applying it gives the
   new text), just less precise, and ``approximate`` is set.

The stored/displayed diff text is size-bounded. Added/removed counts are
always computed from the complete diff, even when the text is truncated.
"""

import difflib
from collections.abc import Iterator
from dataclasses import dataclass

DEFAULT_MAX_DIFF_CHARS = 200_000
DEFAULT_MAX_COMPARE_LINES = 5_000
CONTEXT_LINES = 3
TRUNCATION_NOTICE = "… diff truncated: too large to display in full …"

# (tag, i1, i2, j1, j2) as in difflib: previous[i1:i2] became current[j1:j2].
_Opcode = tuple[str, int, int, int, int]


@dataclass(frozen=True)
class DiffResult:
    text: str
    added_lines: int
    removed_lines: int
    truncated: bool  # the text was cut to fit the size limit
    approximate: bool  # the change was too large to compare line by line


def unified_text_diff(
    previous: str,
    current: str,
    *,
    max_chars: int = DEFAULT_MAX_DIFF_CHARS,
    max_compare_lines: int = DEFAULT_MAX_COMPARE_LINES,
) -> DiffResult:
    a, b = _lines(previous), _lines(current)
    opcodes, approximate = _opcodes(a, b, max_compare_lines)

    kept: list[str] = []
    size = 0
    added = removed = 0
    truncated = False
    for line, kind in _unified_lines(a, b, opcodes):
        if kind == "+":
            added += 1
        elif kind == "-":
            removed += 1
        if truncated:
            continue
        if size + len(line) + 1 > max_chars:
            truncated = True
            continue
        kept.append(line)
        size += len(line) + 1
    if truncated:
        kept.append(TRUNCATION_NOTICE)
    return DiffResult("\n".join(kept), added, removed, truncated, approximate)


def _lines(text: str) -> list[str]:
    # An empty page has no lines (not one empty line).
    return text.split("\n") if text else []


def matching_opcodes(
    a: list[str], b: list[str], max_compare: int
) -> tuple[list[tuple[str, int, int, int, int]], bool]:
    """How ``a`` became ``b`` (difflib opcodes), with the bounded work
    described above; True if the middle was too large to match item by item.
    Also used for JSON arrays (``json_diff.py``), one canonical element per item."""
    return _opcodes(a, b, max_compare)


def _opcodes(a: list[str], b: list[str], max_compare_lines: int) -> tuple[list[_Opcode], bool]:
    shortest = min(len(a), len(b))
    head = 0
    while head < shortest and a[head] == b[head]:
        head += 1
    tail = 0
    while tail < shortest - head and a[-1 - tail] == b[-1 - tail]:
        tail += 1
    a_end, b_end = len(a) - tail, len(b) - tail

    opcodes: list[_Opcode] = []
    if head:
        opcodes.append(("equal", 0, head, 0, head))
    approximate = False
    if a_end - head > max_compare_lines or b_end - head > max_compare_lines:
        approximate = True
        opcodes.append((_change_tag(head, a_end, head, b_end), head, a_end, head, b_end))
    elif head < a_end or head < b_end:
        # The middle's first and last lines differ, so its opcodes start and
        # end with a change and never merge with the surrounding "equal" runs.
        matcher = difflib.SequenceMatcher(None, a[head:a_end], b[head:b_end])
        for tag, i1, i2, j1, j2 in matcher.get_opcodes():
            opcodes.append((tag, i1 + head, i2 + head, j1 + head, j2 + head))
    if tail:
        opcodes.append(("equal", a_end, len(a), b_end, len(b)))
    return opcodes, approximate


def _change_tag(i1: int, i2: int, j1: int, j2: int) -> str:
    if i1 == i2:
        return "insert"
    if j1 == j2:
        return "delete"
    return "replace"


def _groups(opcodes: list[_Opcode], n: int) -> Iterator[list[_Opcode]]:
    """Split changes into hunks with up to ``n`` lines of context
    (the same rule as ``difflib.SequenceMatcher.get_grouped_opcodes``)."""
    if not any(op[0] != "equal" for op in opcodes):
        return
    codes = list(opcodes)
    tag, i1, i2, j1, j2 = codes[0]
    if tag == "equal":
        codes[0] = (tag, max(i1, i2 - n), i2, max(j1, j2 - n), j2)
    tag, i1, i2, j1, j2 = codes[-1]
    if tag == "equal":
        codes[-1] = (tag, i1, min(i2, i1 + n), j1, min(j2, j1 + n))
    group: list[_Opcode] = []
    for tag, i1, i2, j1, j2 in codes:
        if tag == "equal" and i2 - i1 > 2 * n:
            group.append((tag, i1, min(i2, i1 + n), j1, min(j2, j1 + n)))
            yield group
            group = []
            i1, j1 = max(i1, i2 - n), max(j1, j2 - n)
        group.append((tag, i1, i2, j1, j2))
    if group and not (len(group) == 1 and group[0][0] == "equal"):
        yield group


def _range(start: int, stop: int) -> str:
    # Hunk header range, as in difflib: "line" or "line,count" (1-based).
    beginning = start + 1
    length = stop - start
    if length == 1:
        return str(beginning)
    if not length:
        beginning -= 1
    return f"{beginning},{length}"


def _unified_lines(a: list[str], b: list[str], opcodes: list[_Opcode]) -> Iterator[tuple[str, str]]:
    """Yield (diff line, kind) where kind is "+", "-", or "" (header/context)."""
    started = False
    for group in _groups(opcodes, CONTEXT_LINES):
        if not started:
            started = True
            yield "--- previous", ""
            yield "+++ current", ""
        first, last = group[0], group[-1]
        yield f"@@ -{_range(first[1], last[2])} +{_range(first[3], last[4])} @@", ""
        for tag, i1, i2, j1, j2 in group:
            if tag == "equal":
                for line in a[i1:i2]:
                    yield " " + line, ""
                continue
            if tag in ("replace", "delete"):
                for line in a[i1:i2]:
                    yield "-" + line, "-"
            if tag in ("replace", "insert"):
                for line in b[j1:j2]:
                    yield "+" + line, "+"
