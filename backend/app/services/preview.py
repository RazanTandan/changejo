"""Preview: fetch a URL and show the text a monitor would track. Saves nothing."""

import asyncio
import re
from dataclasses import dataclass

from app.core.config import Settings
from app.services.content import PageContent, process_content
from app.services.errors import PageFetchError
from app.services.extraction_config import FULL_PAGE
from app.services.safe_fetcher import FetchError, FetchResult, SafeFetcher

_NEEDS_JAVASCRIPT = re.compile(
    r"enable javascript|javascript is (?:disabled|required|not enabled)|"
    r"requires javascript|turn on javascript",
    re.IGNORECASE,
)

LITTLE_TEXT_CHARS = 500

WARNING_EMPTY = (
    "No readable text was found. The page may build its content with JavaScript, "
    "which this tool does not run, so it cannot be monitored reliably."
)
WARNING_JAVASCRIPT = (
    "The page says it needs JavaScript. This tool reads the page without running "
    "JavaScript, so the text below may not match what you see in a browser."
)
WARNING_LITTLE_TEXT = (
    "Only {length} characters of text were found. If the page shows more in your "
    "browser, it probably loads its content with JavaScript, which this tool does "
    "not run; that content will not be monitored."
)
WARNING_TRUNCATED = (
    "The page has more text than the configured limit ({limit} characters). "
    "Only the first part is monitored; changes after it will not be detected."
)


@dataclass(frozen=True)
class PagePreview:
    fetch: FetchResult
    content: PageContent
    warnings: list[str]


async def preview_page(url: str, *, fetcher: SafeFetcher, settings: Settings) -> PagePreview:
    try:
        result = await fetcher.fetch(url)
    except FetchError as exc:
        raise PageFetchError(exc.code, exc.message) from exc

    # HTML parsing is CPU work; run it off the event loop so the API stays responsive.
    content = await asyncio.to_thread(
        process_content,
        result.body,
        result.charset,
        FULL_PAGE,
        max_chars=settings.max_extracted_text_chars,
    )
    return PagePreview(fetch=result, content=content, warnings=_warnings(content, settings))


def _warnings(content: PageContent, settings: Settings) -> list[str]:
    warnings: list[str] = []
    if not content.text:
        warnings.append(WARNING_EMPTY)
    elif len(content.text) < 1000 and _NEEDS_JAVASCRIPT.search(content.text):
        warnings.append(WARNING_JAVASCRIPT)
    elif len(content.text) < LITTLE_TEXT_CHARS:
        warnings.append(WARNING_LITTLE_TEXT.format(length=len(content.text)))
    if content.truncated:
        warnings.append(WARNING_TRUNCATED.format(limit=settings.max_extracted_text_chars))
    return warnings
