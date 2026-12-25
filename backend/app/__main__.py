"""Run the backend with ``uv run python -m app``.

Host and port come from validated settings, so the loopback-only default
cannot be bypassed by forgetting a command-line flag.
"""

from pathlib import Path

import uvicorn

from app.core.config import get_settings


def main() -> None:
    settings = get_settings()
    reload = settings.env == "development"
    uvicorn.run(
        # Factory: uvicorn calls create_app() at startup, so merely importing
        # app.main (as the tests do) never reads the real .env.
        "app.main:create_app",
        factory=True,
        host=settings.bind_host,
        port=settings.bind_port,
        log_level=settings.log_level.lower(),
        reload=reload,
        # Watch only our source code, not .venv (installing packages there
        # would otherwise trigger endless reloads). Only when reloading:
        # otherwise uvicorn warns "Current configuration will not reload".
        reload_dirs=[str(Path(__file__).resolve().parent)] if reload else None,
        # Hide the "server: uvicorn" header.
        server_header=False,
    )


if __name__ == "__main__":
    main()
