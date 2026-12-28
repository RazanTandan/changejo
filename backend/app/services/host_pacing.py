"""Per-host pacing for the safe fetcher: be polite to every website.

At most one request to a host at a time, and at least ``spacing_seconds``
between the end of one fetch's request and the start of another fetch's
request to the same host. The hops of one fetch (redirects within the same
site, e.g. http -> https) follow each other without the pause, like a browser.

In memory: ChangeJo runs one backend process (as in V1). Waiting for a turn
does not count against a fetch's time limit (see ``safe_fetcher.py``), so a
queue of monitors on one site never turns into timeouts.
"""

import asyncio
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass

# Keep at most this many finished hosts in memory before forgetting old ones.
_REMEMBERED_HOSTS = 256


@dataclass(frozen=True)
class _Last:
    finished: float
    fetch: object


class HostPacer:
    def __init__(
        self, spacing_seconds: float, *, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._spacing = spacing_seconds
        self._clock = clock
        self._locks: dict[str, asyncio.Lock] = {}
        self._users: dict[str, int] = {}
        self._last: dict[str, _Last] = {}

    @asynccontextmanager
    async def turn(self, host: str, fetch: object) -> AsyncIterator[None]:
        """Wait for this host's turn, then hold it for one request.

        ``fetch`` identifies the fetch (any object, compared by identity): its
        own consecutive requests to a host are not spaced apart.
        """
        lock = self._locks.setdefault(host, asyncio.Lock())
        self._users[host] = self._users.get(host, 0) + 1
        try:
            async with lock:
                last = self._last.get(host)
                if last is not None and last.fetch is not fetch:
                    wait = last.finished + self._spacing - self._clock()
                    if wait > 0:
                        await asyncio.sleep(wait)
                try:
                    yield
                finally:
                    self._last[host] = _Last(self._clock(), fetch)
        finally:
            self._users[host] -= 1
            if self._users[host] == 0:
                del self._users[host]
                del self._locks[host]
            self._forget_old()

    def _forget_old(self) -> None:
        if len(self._last) <= _REMEMBERED_HOSTS:
            return
        now = self._clock()
        for host, last in list(self._last.items()):
            if host not in self._locks and last.finished + self._spacing <= now:
                del self._last[host]
