"""Logging setup.

Logs go to stderr in a plain, readable format. Never log secrets or full
response bodies; later modules redact URLs before logging them.
"""

import logging


def configure_logging(level: str) -> None:
    # basicConfig only adds a handler if none exists yet, so it does not
    # remove handlers installed by uvicorn or by the test framework.
    logging.basicConfig(
        format="%(asctime)s %(levelname)-8s %(name)s: %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S%z",
    )
    logging.getLogger().setLevel(level)
    # APScheduler logs every wake-up at INFO ("Running job ..."): too noisy.
    logging.getLogger("apscheduler").setLevel(max(logging.getLogger().level, logging.WARNING))
