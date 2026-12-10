"""Conservative, deterministic text normalization.

Goal: ignore *formatting* differences that are not real content changes,
while never touching content itself (words, numbers, dates, prices,
punctuation, headings, table values, or the order of lines).

Steps, in order:
1. Line endings -> "\\n".
2. Unicode NFC (e.g. "e" + combining accent and "é" become identical).
3. Invisible characters removed: zero-width space, BOM, soft hyphen, and
   control characters other than newline and tab.
4. Unicode space separators (non-breaking space etc.) and tabs -> " ".
5. Runs of spaces -> one space; each line trimmed.
6. At most one blank line in a row; leading/trailing blank lines removed.

``normalize_text`` is idempotent: normalizing twice gives the same result.
"""

import re
import unicodedata

# Zero-width space, word joiner, BOM/zero-width no-break space, soft hyphen.
# (Zero-width joiners U+200C/U+200D are kept: they change how emoji and some
# scripts render.)
_INVISIBLE = dict.fromkeys(map(ord, "​⁠﻿­"))
_SPACES = re.compile(r"[ \t]+")
_BLANK_RUNS = re.compile(r"\n{3,}")


def normalize_text(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = unicodedata.normalize("NFC", text)
    text = text.translate(_INVISIBLE)
    text = "".join(_clean_char(ch) for ch in text)
    lines = (_SPACES.sub(" ", line).strip() for line in text.split("\n"))
    text = "\n".join(lines)
    text = _BLANK_RUNS.sub("\n\n", text)
    return text.strip("\n")


def _clean_char(ch: str) -> str:
    if ch in "\n\t ":
        return ch
    category = unicodedata.category(ch)
    if category == "Zs":  # space separators: NBSP, thin space, ideographic space, ...
        return " "
    if category == "Cc":  # other control characters (NUL, BEL, ...)
        return ""
    if category in ("Zl", "Zp"):  # Unicode line/paragraph separators
        return "\n"
    return ch
