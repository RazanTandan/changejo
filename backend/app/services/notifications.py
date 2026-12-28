"""Optional Telegram notifications for detected changes.

Telegram is optional: with no token configured, ``TelegramNotifier.from_settings``
returns None and the app works exactly the same, just without messages.

What is sent: the monitor's name, its URL, when the change was detected, how
many lines changed, and a link to the change page if ``APP_PUBLIC_BASE_URL`` is
set. Never page text: the page could contain anything.

When: only for detected changes (not baselines, unchanged or failed checks),
and only *after* the check result is committed. A Telegram problem is logged
and never undoes or fails a check (see ``CheckRunner``).

Secret handling: the bot token is part of the Telegram API address
(``/bot<token>/sendMessage``), and HTTP libraries like to put addresses in
their error messages. So no library exception text, traceback or address ever
leaves this module: errors are re-raised as ``NotificationError`` with a
message written here, and exception chaining is cut (``from None``).

Rate limits: Telegram allows about one message per second per chat and answers
"429 Too Many Requests" (with ``retry_after``) beyond that. Several changes can
be detected at once (e.g. catching up after a restart), so messages are sent one
at a time, at least ``min_interval_seconds`` apart, and a 429 is retried once
after the requested wait (if it is reasonable).

This module only contacts the fixed Telegram API host. Monitored websites are
contacted only by ``safe_fetcher``.
"""

import asyncio
import json
import ssl
import unicodedata
from dataclasses import dataclass
from datetime import datetime

import aiohttp
from pydantic import SecretStr

from app.core.config import Settings
from app.services.safe_fetcher import default_ssl_context

TELEGRAM_API = "https://api.telegram.org"
REQUEST_TIMEOUT_SECONDS = 10.0
MAX_RESPONSE_BYTES = 64 * 1024
NAME_MAX = 200
URL_MAX = 500
MIN_INTERVAL_SECONDS = 1.0
MAX_RETRY_AFTER_SECONDS = 30.0
TEST_MESSAGE = "ChangeJo test message: Telegram notifications are working."


class NotificationError(Exception):
    """Sending failed. ``message`` is safe to log and to show (no secrets)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class ChangeNotice:
    change_id: int
    monitor_name: str
    monitor_url: str
    detected_at: datetime
    added_lines: int
    removed_lines: int
    # JSON monitors (V3): values (paths) changed, added, removed; None for pages.
    json_paths: tuple[int, int, int] | None = None


def format_change_message(notice: ChangeNotice, public_base_url: str | None) -> str:
    """Plain text (no Markdown/HTML parsing, so names can't inject formatting)."""
    lines = [
        f"Change detected: {_clip(notice.monitor_name, NAME_MAX)}",
        _clip(notice.monitor_url, URL_MAX),
        f"Detected: {notice.detected_at.strftime('%Y-%m-%d %H:%M')} UTC",
        f"Lines: +{notice.added_lines} added, -{notice.removed_lines} removed",
    ]
    if notice.json_paths is not None:
        changed, added, removed = notice.json_paths
        lines.append(f"Values: {changed} changed, {added} added, {removed} removed")
    if public_base_url:
        lines.append(f"Details: {public_base_url}/changes/{notice.change_id}")
    return "\n".join(lines)


class TelegramNotifier:
    def __init__(
        self,
        token: SecretStr,
        chat_id: str,
        *,
        public_base_url: str | None = None,
        api_base: str = TELEGRAM_API,  # tests point this at a local fake
        ssl_context: ssl.SSLContext | None = None,
        timeout_seconds: float = REQUEST_TIMEOUT_SECONDS,
        min_interval_seconds: float = MIN_INTERVAL_SECONDS,
    ) -> None:
        self._token = token
        self._chat_id = chat_id
        self._public_base_url = public_base_url
        self._api_base = api_base
        self._ssl_context = ssl_context or default_ssl_context()
        self._timeout = aiohttp.ClientTimeout(total=timeout_seconds)
        self._min_interval = min_interval_seconds
        self._lock = asyncio.Lock()  # one message at a time
        self._last_sent: float | None = None

    @classmethod
    def from_settings(cls, settings: Settings) -> TelegramNotifier | None:
        if settings.telegram_bot_token is None or settings.telegram_chat_id is None:
            return None
        return cls(
            settings.telegram_bot_token,
            settings.telegram_chat_id,
            public_base_url=settings.public_base_url,
        )

    async def send_change(self, notice: ChangeNotice) -> None:
        await self._send(format_change_message(notice, self._public_base_url))

    async def send_test(self) -> None:
        await self._send(TEST_MESSAGE)

    async def _send(self, text: str) -> None:
        async with self._lock:
            for attempt in (1, 2):
                await self._wait_for_turn()
                status, body = await self._post(text)
                if status == 200 and _is_ok(body):
                    return
                wait = _retry_after(body) if status == 429 else None
                if attempt == 1 and wait is not None and wait <= MAX_RETRY_AFTER_SECONDS:
                    await asyncio.sleep(wait)
                    continue
                raise NotificationError(
                    "telegram_rejected",
                    f"Telegram rejected the message (HTTP {status}): {self._description(body)}",
                )

    async def _wait_for_turn(self) -> None:
        loop = asyncio.get_running_loop()
        if self._last_sent is not None:
            delay = self._last_sent + self._min_interval - loop.time()
            if delay > 0:
                await asyncio.sleep(delay)
        self._last_sent = loop.time()

    async def _post(self, text: str) -> tuple[int, bytes]:
        url = f"{self._api_base}/bot{self._token.get_secret_value()}/sendMessage"
        payload = {
            "chat_id": self._chat_id,
            "text": text,
            # Don't let Telegram fetch the monitored page to build a preview.
            "link_preview_options": {"is_disabled": True},
        }
        try:
            connector = aiohttp.TCPConnector(ssl=self._ssl_context)
            async with (
                aiohttp.ClientSession(
                    connector=connector, timeout=self._timeout, trust_env=False
                ) as session,
                session.post(url, json=payload, allow_redirects=False) as response,
            ):
                status = response.status
                body = await response.content.read(MAX_RESPONSE_BYTES)
        except TimeoutError:
            raise NotificationError("telegram_timeout", "Telegram did not answer in time") from None
        except (aiohttp.ClientError, OSError) as exc:
            # Only the exception's type: its text may contain the address (token).
            raise NotificationError(
                "telegram_unreachable", f"Could not reach Telegram ({type(exc).__name__})"
            ) from None
        return status, body

    def _description(self, body: bytes) -> str:
        """Telegram's own explanation ("Unauthorized", "chat not found"), cleaned."""
        try:
            data = json.loads(body)
            text = str(data.get("description", "")) if isinstance(data, dict) else ""
        except ValueError:
            text = ""
        text = text.replace(self._token.get_secret_value(), "***")
        cleaned = "".join(ch for ch in text if unicodedata.category(ch)[0] != "C")
        return _clip(cleaned, 200) or "no details"


def _is_ok(body: bytes) -> bool:
    try:
        data = json.loads(body)
    except ValueError:
        return False
    return isinstance(data, dict) and data.get("ok") is True


def _retry_after(body: bytes) -> float | None:
    """Seconds Telegram asks us to wait before trying again, if it said."""
    try:
        data = json.loads(body)
        value = data["parameters"]["retry_after"]
    except ValueError, KeyError, TypeError:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float) or value < 0:
        return None
    return float(value)


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"
