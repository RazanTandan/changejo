"""Run the backend with ``uv run python -m app``.

Host and port come from validated settings, so the loopback-only default
cannot be bypassed by forgetting a command-line flag.
"""

import uvicorn

from app.core.config import get_settings


def main() -> None:
    settings = get_settings()
    uvicorn.run(
        "app.main:app",
        host=settings.bind_host,
        port=settings.bind_port,
        log_level=settings.log_level.lower(),
        reload=settings.env == "development",
        # Hide the "server: uvicorn" header.
        server_header=False,
    )


if __name__ == "__main__":
    main()
