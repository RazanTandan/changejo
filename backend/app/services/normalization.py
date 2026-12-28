"""Conservative, deterministic text normalization.

Goal: ignore *formatting* differences that are not real content changes,
while never touching content itself (words, numbers, dates, prices,
punctuation, headings, table values, or the order of lines).

Steps, in order:
1. Line endings -> "\\n".
2. Invisible characters removed: zero-width space, BOM, soft hyphen, and
   control characters other than newline and tab.
3. Unicode space separators (non-breaking space etc.) and tabs -> " ".
4. Unicode NFC (e.g. "e" + combining accent and "é" become identical). This
   runs after steps 2-3, because removing a character can bring a letter and
   its accent together; composing first would leave them uncomposed until a
   second pass, and normalizing twice must not change the text.
5. Runs of spaces -> one space; each line trimmed.
6. At most one blank line in a row; leading/trailing blank lines removed.

``normalize_text`` is idempotent: normalizing twice gives the same result.

``fold_case`` is the optional "ignore letter case" step (V3, off by
default): applied to the comparison text only, never to the saved text.

These rules are the **standard normalization, version ``text-1``** (V3). Saved
versions record the version their text was made with, so the rules must never
change in place: a change of rules means a new version (``text-2``), and texts
of different versions are never compared with each other.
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
    text = text.translate(_INVISIBLE)
    text = "".join(_clean_char(ch) for ch in text)
    text = unicodedata.normalize("NFC", text)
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


def fold_case(text: str) -> str:
    """``text`` with letter case removed, for comparing only ("ignore letter case").

    ``str.casefold`` is the Unicode case folding meant for caseless matching
    (stronger than ``lower()``: "Straße" and "STRASSE" both become "strasse").
    It only changes letters: digits, punctuation, spaces and line breaks are
    kept, so numbers, dates, prices and line order still count. NFC is applied
    again because folding can leave a letter and its accent uncomposed.
    """
    return unicodedata.normalize("NFC", text.casefold())
