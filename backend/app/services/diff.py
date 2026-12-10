"""Readable line-by-line difference between two versions of a page's text.

Uses Python's standard ``difflib.unified_diff`` (the format used by
``git diff``): lines starting with "-" were removed, "+" were added, and
" " are unchanged context shown around each change.

The stored/displayed diff is size-bounded. Added/removed counts are always
computed from the complete diff, even when the text is truncated.
"""

import difflib
from dataclasses import dataclass

DEFAULT_MAX_DIFF_CHARS = 200_000
CONTEXT_LINES = 3
TRUNCATION_NOTICE = "… diff truncated: too large to display in full …"


@dataclass(frozen=True)
class DiffResult:
    text: str
    added_lines: int
    removed_lines: int
    truncated: bool


def unified_text_diff(
    previous: str, current: str, *, max_chars: int = DEFAULT_MAX_DIFF_CHARS
) -> DiffResult:
    lines = difflib.unified_diff(
        _lines(previous),
        _lines(current),
        fromfile="previous",
        tofile="current",
        lineterm="",
        n=CONTEXT_LINES,
    )
    kept: list[str] = []
    size = 0
    added = removed = 0
    truncated = False
    for index, line in enumerate(lines):
        # The first two lines are always the "--- previous" / "+++ current"
        # headers. (Checking by position, not prefix: a page line "++ x"
        # appears in the diff as "+++ x" and must still count as added.)
        if index >= 2 and line.startswith("+"):
            added += 1
        elif index >= 2 and line.startswith("-"):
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
    return DiffResult("\n".join(kept), added, removed, truncated)


def _lines(text: str) -> list[str]:
    # An empty page has no lines (not one empty line).
    return text.split("\n") if text else []
