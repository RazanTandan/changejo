"""Repository-wide checks: every committed text file is UTF-8 with LF line endings."""

import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
BINARY_SUFFIXES = {".ico", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".woff", ".woff2"}
# How common characters look after UTF-8 bytes are misread as Windows-1252
# (written with escapes so this file doesn't trip its own check).
DOUBLE_ENCODED = ("\u00e2\u20ac", "\u00e2\u201d", "\u00c3\u00a9", "\u00c2\u00a0")


def _repo_text_files() -> list[Path]:
    result = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard"],  # noqa: S607
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    files = [REPO_ROOT / name for name in result.stdout.splitlines()]
    return [f for f in files if f.is_file() and f.suffix.lower() not in BINARY_SUFFIXES]


def test_text_files_are_utf8_with_lf_line_endings() -> None:
    files = _repo_text_files()
    assert len(files) > 20  # sanity: we really scanned the repository
    problems = []
    for path in files:
        data = path.read_bytes()
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            problems.append(f"{path.relative_to(REPO_ROOT)}: not UTF-8")
        else:
            # UTF-8 that was decoded as Windows-1252 and saved again turns an
            # em dash or box line into three odd characters (happened once to
            # README.md).
            if any(garbled in text for garbled in DOUBLE_ENCODED):
                problems.append(f"{path.relative_to(REPO_ROOT)}: double-encoded characters")
        if b"\r\n" in data:
            problems.append(f"{path.relative_to(REPO_ROOT)}: CRLF line endings")
    assert problems == []
