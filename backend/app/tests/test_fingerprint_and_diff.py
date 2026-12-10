import difflib
import hashlib
import random
import subprocess
import sys
import time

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


def _apply(previous: str, diff_text: str) -> str:
    """Apply a unified diff produced by ``unified_text_diff`` to ``previous``."""
    old = previous.split("\n") if previous else []
    new: list[str] = []
    pos = 0
    for line in diff_text.split("\n")[2:] if diff_text else []:
        if line.startswith("@@"):
            start = int(line.split()[1][1:].split(",")[0])
            length = line.split()[1][1:].split(",")
            # "-0,0" (pure insertion at the top) means "after line 0".
            hunk_start = start if len(length) > 1 and length[1] == "0" else start - 1
            new.extend(old[pos:hunk_start])
            pos = hunk_start
        elif line.startswith((" ", "-")):
            assert old[pos] == line[1:], "context/removed line does not match"
            if line.startswith(" "):
                new.append(line[1:])
            pos += 1
        elif line.startswith("+"):
            new.append(line[1:])
    new.extend(old[pos:])
    return "\n".join(new)


def test_diff_round_trips_and_matches_difflib_format() -> None:
    rng = random.Random(42)
    for _ in range(3000):
        a = "\n".join(rng.choice("abcde") for _ in range(rng.randint(0, 15)))
        b = "\n".join(rng.choice("abcde") for _ in range(rng.randint(0, 15)))
        for limit in (5_000, 3):  # exact, and forced approximate for larger changes
            result = unified_text_diff(a, b, max_compare_lines=limit)
            assert _apply(a, result.text) == b, (a, b, limit)
            body = result.text.split("\n")[2:] if result.text else []
            assert result.added_lines == sum(x.startswith("+") for x in body)
            assert result.removed_lines == sum(x.startswith("-") for x in body)
        # Same output as Python's difflib whenever the first/last lines differ
        # or one side is empty (then there is nothing to set aside, so the
        # comparison is identical).
        a_lines, b_lines = (a.split("\n") if a else []), (b.split("\n") if b else [])
        nothing_to_set_aside = (
            not a_lines or not b_lines or (a_lines[0] != b_lines[0] and a_lines[-1] != b_lines[-1])
        )
        if nothing_to_set_aside:
            expected = difflib.unified_diff(
                a_lines, b_lines, fromfile="previous", tofile="current", lineterm="", n=3
            )
            assert unified_text_diff(a, b).text == "\n".join(expected)


def test_local_edit_in_large_page_is_exact() -> None:
    before = "\n".join(f"paragraph {i}" for i in range(100_000))
    after = before.replace("paragraph 50000\n", "paragraph 50000 (updated)\n")
    result = unified_text_diff(before, after)
    assert result.approximate is False
    assert (result.added_lines, result.removed_lines) == (1, 1)
    assert "@@ -49998,7 +49998,7 @@" in result.text


def test_hostile_repetitive_pages_are_diffed_quickly() -> None:
    # ~100 distinct lines each repeated ~1000 times: difflib's worst case
    # (took ~26 s before the line limit was added).
    rng = random.Random(3)
    values = [f"v{i}" for i in range(101)]
    before = "\n".join(rng.choice(values) for _ in range(100_000))
    after = "\n".join(rng.choice(values) for _ in range(100_000))
    started = time.perf_counter()
    result = unified_text_diff(before, after)
    assert time.perf_counter() - started < 10
    assert result.approximate is True
    assert _apply(before, unified_text_diff(before, after, max_chars=10**9).text) == after
