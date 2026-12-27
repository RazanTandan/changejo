"""Response bytes -> normalized text + fingerprint.

The single pipeline used by both the preview and scheduled checks, so a page
is always processed the same way. ``process_content`` chooses the extraction
from the monitor's settings; for the whole page (V1 behavior):

    extract_text -> normalize_text -> (bounded length) -> content_hash
"""

from dataclasses import dataclass

from app.db.models import ExtractionMode
from app.services.extraction import EXTRACTOR_VERSION, extract_text
from app.services.extraction_config import ExtractionConfig
from app.services.fingerprint import content_hash
from app.services.normalization import normalize_text


@dataclass(frozen=True)
class PageContent:
    text: str  # normalized, possibly truncated to the configured limit
    content_hash: str  # SHA-256 of ``text``
    title: str | None
    truncated: bool  # True if the page had more text than the limit
    full_length: int  # length of the normalized text before truncation
    encoding: str | None
    extractor_version: str
    match_count: int | None = None  # elements/values matched; None for whole page/JSON


def process_content(
    body: bytes, charset: str | None, config: ExtractionConfig, *, max_chars: int
) -> PageContent:
    """CPU-bound: call via ``asyncio.to_thread`` from async code.

    Never falls back to another mode: a mode this version can't process is an
    error, not the whole page.
    """
    if config.mode == ExtractionMode.HTML_FULL_PAGE:
        return process_html(body, charset, max_chars=max_chars)
    raise ValueError(f"Extraction mode {config.mode} is not implemented")


def process_html(body: bytes, charset: str | None, *, max_chars: int) -> PageContent:
    """CPU-bound (HTML parsing): call via ``asyncio.to_thread`` from async code."""
    page = extract_text(body, charset)
    text = normalize_text(page.text)
    full_length = len(text)
    truncated = full_length > max_chars
    if truncated:
        text = _truncate_at_line(text, max_chars)
    return PageContent(
        text=text,
        content_hash=content_hash(text),
        title=page.title,
        truncated=truncated,
        full_length=full_length,
        encoding=page.encoding,
        extractor_version=EXTRACTOR_VERSION,
    )


def _truncate_at_line(text: str, max_chars: int) -> str:
    """Keep at most ``max_chars``, ending on a whole line when possible, so the
    result stays normalized and the cut point is deterministic."""
    cut = text[:max_chars]
    newline = cut.rfind("\n")
    if newline > max_chars // 2:
        cut = cut[:newline]
    return cut.rstrip()
