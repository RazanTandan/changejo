import hashlib
import subprocess
import sys

from app.services.diff import TRUNCATION_NOTICE, unified_text_diff
from app.services.fingerprint import content_hash
from app.services.normalization import normalize_text

# --- SHA-256 fingerprint --------------------------------------------------------


def test_known_sha256_vectors() -> None:
    assert content_hash("") == "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    assert content_hash("abc") == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"


def test_hash_uses_utf8_bytes() -> None:
    # "é" is the two bytes C3 A9 in UTF-8 (it would be one byte, E9, in Latin-1).
    assert content_hash("é") == hashlib.sha256(b"\xc3\xa9").hexdigest()
    assert content_hash("é") != hashlib.sha256(b"\xe9").hexdigest()


def test_hash_is_stable_across_processes() -> None:
    # Python's built-in hash() changes per process; ours must not.
    code = "from app.services.fingerprint import content_hash; print(content_hash('stable'))"
    outputs = {
        subprocess.run(  # noqa: S603
            [sys.executable, "-c", code], capture_output=True, text=True, check=True
        ).stdout.strip()
        for _ in range(2)
    }
    assert outputs == {content_hash("stable")}


def test_formatting_differences_give_same_hash_content_differences_do_not() -> None:
    a = normalize_text("Hello world  \r\n")
    b = normalize_text("Hello world\n")
    c = normalize_text("Hello world!\n")
    assert content_hash(a) == content_hash(b)
    assert content_hash(a) != content_hash(c)


# --- unified diff ----------------------------------------------------------------


def test_identical_text_has_empty_diff() -> None:
    result = unified_text_diff("a\nb", "a\nb")
    assert (result.text, result.added_lines, result.removed_lines) == ("", 0, 0)


def test_changed_line_is_shown_as_removed_and_added() -> None:
    result = unified_text_diff("Version 1.0\nStable", "Version 1.1\nStable")
    assert result.text.split("\n") == [
        "--- previous",
        "+++ current",
        "@@ -1,2 +1,2 @@",
        "-Version 1.0",
        "+Version 1.1",
        " Stable",
    ]
    assert (result.added_lines, result.removed_lines, result.truncated) == (1, 1, False)


def test_context_is_limited_to_three_lines() -> None:
    before = "\n".join(f"line {i}" for i in range(20))
    after = before.replace("line 10", "LINE TEN")
    text = unified_text_diff(before, after).text
    assert " line 7" in text and " line 13" in text
    assert " line 6" not in text and " line 14" not in text


def test_lines_that_look_like_diff_headers_are_counted() -> None:
    result = unified_text_diff("x", "x\n++ plus plus\n-- minus minus")
    assert (result.added_lines, result.removed_lines) == (2, 0)
    result = unified_text_diff("x\n-- gone", "x")
    assert (result.added_lines, result.removed_lines) == (0, 1)


def test_empty_previous_or_current() -> None:
    added = unified_text_diff("", "new line")
    assert (added.added_lines, added.removed_lines) == (1, 0)
    removed = unified_text_diff("old line", "")
    assert (removed.added_lines, removed.removed_lines) == (0, 1)


def test_large_diff_is_truncated_with_notice_but_counts_are_complete() -> None:
    before = "\n".join(f"old {i}" for i in range(10_000))
    after = "\n".join(f"new {i}" for i in range(10_000))
    result = unified_text_diff(before, after, max_chars=5_000)
    assert result.truncated is True
    assert len(result.text) <= 5_000 + len(TRUNCATION_NOTICE) + 1
    assert result.text.endswith(TRUNCATION_NOTICE)
    assert (result.added_lines, result.removed_lines) == (10_000, 10_000)
