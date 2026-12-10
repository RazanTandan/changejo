"""Repository-wide checks: every committed text file is UTF-8 with LF line endings."""

import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
BINARY_SUFFIXES = {".ico", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".woff", ".woff2"}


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
            data.decode("utf-8")
        except UnicodeDecodeError:
            problems.append(f"{path.relative_to(REPO_ROOT)}: not UTF-8")
        if b"\r\n" in data:
            problems.append(f"{path.relative_to(REPO_ROOT)}: CRLF line endings")
    assert problems == []
