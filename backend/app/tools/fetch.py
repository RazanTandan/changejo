"""Try the safe fetcher from the command line (development aid).

    uv run python -m app.tools.fetch https://example.com/

Uses exactly the same fetcher, limits, and security policy as the app
(settings from .env). Prints what happened; never saves anything.
"""

import asyncio
import sys

from app.core.config import get_settings
from app.services.safe_fetcher import FetchError, SafeFetcher


async def run(url: str) -> int:
    fetcher = SafeFetcher.from_settings(get_settings())
    try:
        result = await fetcher.fetch(url)
    except FetchError as exc:
        status = f" (HTTP {exc.http_status})" if exc.http_status else ""
        print(f"BLOCKED/FAILED  [{exc.code}]{status}: {exc.message}")
        return 1
    print("OK")
    print(f"  requested URL : {result.requested_url}")
    print(f"  final URL     : {result.final_url}")
    print(f"  redirects     : {result.redirect_count}")
    print(f"  HTTP status   : {result.status_code}")
    print(f"  content type  : {result.content_type} (charset: {result.charset})")
    print(f"  bytes         : {result.response_bytes} on the wire, {len(result.body)} decoded")
    print(f"  time          : {result.duration_ms} ms")
    preview = result.body[:300].decode("utf-8", "replace")
    print(f"  first bytes   : {preview!r}")
    return 0


def main() -> None:
    if len(sys.argv) != 2:
        print("usage: uv run python -m app.tools.fetch <url>")
        sys.exit(2)
    sys.exit(asyncio.run(run(sys.argv[1])))


if __name__ == "__main__":
    main()
