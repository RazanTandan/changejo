"""Logging setup.

Logs go to stderr in a plain, readable format. Never log secrets or full
response bodies; later modules redact URLs before logging them.
"""

import logging


def configure_logging(level: str) -> None:
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)-8s %(name)s: %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S%z",
        force=True,
    )
