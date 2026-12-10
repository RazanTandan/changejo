import random

import pytest

from app.services.normalization import normalize_text


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("a\r\nb\rc", "a\nb\nc"),  # line endings
        ("é", "é"),  # NFC: e + combining accent -> é
        ("5 000 km", "5 000 km"),  # non-breaking spaces
        ("a b　c", "a b c"),  # thin space, ideographic space
        ("a\tb   c", "a b c"),  # tabs and runs of spaces
        ("   padded line   ", "padded line"),
        ("zero​width﻿ soft­hyphen", "zerowidth softhyphen"),
        ("nul\x00 bell\x07", "nul bell"),
        ("a b", "a\nb"),  # Unicode line separator
        ("a\n\n\n\n\nb", "a\n\nb"),  # at most one blank line
        ("\n\n  \n start \n\n end \n\n", "start\n\nend"),
        ("", ""),
    ],
)
def test_normalization_steps(raw: str, expected: str) -> None:
    assert normalize_text(raw) == expected


@pytest.mark.parametrize(
    "content",
    [
        "Price: $1,299.99 (was $1,499.00)",
        "Released 2026-12-10T08:57:08Z, build #4521",
        "Version 3.2.1-rc.1 — breaking: removed `foo()`!",
        "Line A\nLine B\nLine C",
        "Ünïcödé, 日本語, नमस्ते, emoji 👩‍💻",  # ZWJ emoji sequence must survive
        "a | b | c",
    ],
)
def test_content_is_never_changed(content: str) -> None:
    assert normalize_text(content) == content


def test_line_order_is_preserved() -> None:
    assert normalize_text("3\n1\n2") == "3\n1\n2"


@pytest.mark.parametrize(
    "raw",
    [
        "  a   b \r\n\r\n\r\n c\t\td ​ ",
        "é  x",
        "\n\n\n",
        "x\x00\x01\x02y",
        " 　 ",
    ],
)
def test_normalization_is_idempotent(raw: str) -> None:
    once = normalize_text(raw)
    assert normalize_text(once) == once


def test_removed_character_between_letter_and_accent_is_idempotent() -> None:
    # Removing the soft hyphen / NUL brings "e" next to its combining accent;
    # the result must already be composed, or a second pass would change it.
    for raw in ("e\u00ad\u0301", "e\x00\u0301", "e\u200b\u0301"):
        once = normalize_text(raw)
        assert once == "\u00e9"
        assert normalize_text(once) == once


def test_idempotent_on_random_tricky_text() -> None:
    alphabet = "ae \t\n\r\u00a0\u00ad\u200b\ufeff\x00\x07\u0301\u0308\u2028\u2029\u3000\u2000"
    rng = random.Random(1234)
    for _ in range(3000):
        raw = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 12)))
        once = normalize_text(raw)
        assert normalize_text(once) == once, ascii(raw)


def test_formatting_only_differences_normalize_equal() -> None:
    a = "<p>Hello world</p>  \r\n\r\n\r\nNext line"
    b = "<p>Hello world</p>\nNext line"
    assert normalize_text(a).replace("\n\n", "\n") == normalize_text(b)
