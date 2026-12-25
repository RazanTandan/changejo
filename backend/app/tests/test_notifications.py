"""Telegram notifications: message content, failure isolation, secret safety.

A fake Telegram API runs on 127.0.0.1 and records every request, so these
tests never contact the real Telegram.
"""

import asyncio
import logging
import socket
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr

from app.db.models import ChangeEvent
from app.main import create_app
from app.services.notifications import (
    TEST_MESSAGE,
    ChangeNotice,
    NotificationError,
    TelegramNotifier,
    format_change_message,
)
from app.tests.conftest import make_settings
from app.tests.test_checks import StubWebsite, check, count, create, page

TOKEN = "123456789:AAFakeTokenForTestsOnly_abcdefghijkl"
SECRET_PART = "FakeTokenForTestsOnly"


class FakeTelegram:
    """Records sendMessage calls; ``status``/``body``/``gate`` shape the reply."""

    def __init__(self) -> None:
        self.messages: list[dict[str, Any]] = []
        self.paths: list[str] = []
        self.status = 200
        self.body: dict[str, Any] | str = {"ok": True, "result": {}}
        self.gate: asyncio.Event | None = None
        self.headers: dict[str, str] = {}
        # One-off replies used before falling back to status/body: (status, body).
        self.queued: list[tuple[int, dict[str, Any]]] = []
        self.times: list[float] = []
        self.active = 0
        self.max_active = 0
        self.received = asyncio.Event()
        self._runner: web.AppRunner | None = None
        self.base = ""

    async def start(self) -> None:
        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", self._handle)
        self._runner = web.AppRunner(app, access_log=None)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
        self.base = f"http://127.0.0.1:{port}"

    async def close(self) -> None:
        if self._runner is not None:
            await self._runner.cleanup()

    async def _handle(self, request: web.Request) -> web.StreamResponse:
        self.paths.append(request.path)
        self.messages.append(await request.json())
        self.times.append(asyncio.get_running_loop().time())
        self.received.set()
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        try:
            await asyncio.sleep(0.05)  # a little latency, so overlap would show
            if self.gate is not None:
                await self.gate.wait()
        finally:
            self.active -= 1
        if self.queued:
            status, body = self.queued.pop(0)
            return web.json_response(body, status=status)
        if isinstance(self.body, str):
            return web.Response(status=self.status, text=self.body, headers=self.headers)
        return web.json_response(self.body, status=self.status, headers=self.headers)


@pytest.fixture
async def telegram() -> AsyncIterator[FakeTelegram]:
    fake = FakeTelegram()
    await fake.start()
    yield fake
    await fake.close()


def notifier_for(
    fake: FakeTelegram,
    *,
    base_url: str | None = None,
    timeout: float = 5.0,
    min_interval: float = 0.0,
) -> TelegramNotifier:
    return TelegramNotifier(
        SecretStr(TOKEN),
        "42",
        public_base_url=base_url,
        api_base=fake.base,
        timeout_seconds=timeout,
        min_interval_seconds=min_interval,
    )


NOTICE = ChangeNotice(
    change_id=7,
    monitor_name="News",
    monitor_url="https://example.com/news",
    detected_at=datetime(2026, 12, 25, 9, 30, tzinfo=UTC),
    added_lines=3,
    removed_lines=1,
)


def assert_no_secret(text: str) -> None:
    assert SECRET_PART not in text
    assert "abcdefghijkl" not in text


# --- The notifier on its own ---------------------------------------------


async def test_change_message_content_and_request(telegram: FakeTelegram) -> None:
    await notifier_for(telegram, base_url="http://127.0.0.1:3000").send_change(NOTICE)
    assert telegram.paths == [f"/bot{TOKEN}/sendMessage"]
    [payload] = telegram.messages
    assert payload["chat_id"] == "42"
    assert payload["link_preview_options"] == {"is_disabled": True}
    assert "parse_mode" not in payload  # plain text: names can't inject formatting
    assert payload["text"] == (
        "Change detected: News\n"
        "https://example.com/news\n"
        "Detected: 2026-12-25 09:30 UTC\n"
        "Lines: +3 added, -1 removed\n"
        "Details: http://127.0.0.1:3000/changes/7"
    )


async def test_no_link_without_public_base_url(telegram: FakeTelegram) -> None:
    await notifier_for(telegram).send_change(NOTICE)
    assert "Details" not in telegram.messages[0]["text"]
    assert "/changes/" not in telegram.messages[0]["text"]


def test_long_names_and_urls_are_clipped() -> None:
    notice = ChangeNotice(1, "N" * 1000, "https://e.com/" + "x" * 2000, NOTICE.detected_at, 0, 0)
    text = format_change_message(notice, None)
    assert len(text) < 900
    assert "…" in text


async def test_test_message(telegram: FakeTelegram) -> None:
    await notifier_for(telegram).send_test()
    assert telegram.messages[0]["text"] == TEST_MESSAGE


async def test_rejection_explains_without_token(telegram: FakeTelegram) -> None:
    telegram.status = 401
    telegram.body = {"ok": False, "error_code": 401, "description": "Unauthorized"}
    with pytest.raises(NotificationError) as caught:
        await notifier_for(telegram).send_test()
    assert caught.value.code == "telegram_rejected"
    assert "HTTP 401" in caught.value.message
    assert "Unauthorized" in caught.value.message
    assert_no_secret(caught.value.message)


async def test_token_echoed_by_server_is_redacted(telegram: FakeTelegram) -> None:
    telegram.status = 400
    telegram.body = {"ok": False, "description": f"bad bot {TOKEN}\x00\x1b[31m"}
    with pytest.raises(NotificationError) as caught:
        await notifier_for(telegram).send_test()
    assert_no_secret(caught.value.message)
    assert "***" in caught.value.message
    assert "\x00" not in caught.value.message and "\x1b" not in caught.value.message


@pytest.mark.parametrize("body", ["not json", {"ok": False}, {"result": 1}])
async def test_200_without_ok_true_is_a_failure(telegram: FakeTelegram, body: Any) -> None:
    telegram.body = body
    with pytest.raises(NotificationError, match="rejected"):
        await notifier_for(telegram).send_test()


async def test_redirects_are_not_followed(telegram: FakeTelegram) -> None:
    telegram.status = 302
    telegram.body = "moved"
    telegram.headers = {"Location": "/elsewhere"}
    with pytest.raises(NotificationError, match="HTTP 302"):
        await notifier_for(telegram).send_test()
    assert len(telegram.messages) == 1


def unused_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port: int = sock.getsockname()[1]
    return port


async def test_unreachable_telegram_error_has_no_address_or_token() -> None:
    notifier = TelegramNotifier(
        SecretStr(TOKEN), "42", api_base=f"http://127.0.0.1:{unused_port()}"
    )
    with pytest.raises(NotificationError) as caught:
        await notifier.send_test()
    error = caught.value
    assert error.code == "telegram_unreachable"
    assert_no_secret(str(error) + repr(error))
    # The library exception (whose text contains the address) is not attached.
    assert error.__cause__ is None
    assert error.__suppress_context__ is True


async def test_slow_telegram_times_out(telegram: FakeTelegram) -> None:
    telegram.gate = asyncio.Event()  # never released
    with pytest.raises(NotificationError) as caught:
        await notifier_for(telegram, timeout=0.2).send_test()
    assert caught.value.code == "telegram_timeout"
    telegram.gate.set()


RATE_LIMITED = {
    "ok": False,
    "error_code": 429,
    "description": "Too Many Requests: retry after 1",
    "parameters": {"retry_after": 1},
}


async def test_rate_limit_is_retried_once_after_the_requested_wait(
    telegram: FakeTelegram,
) -> None:
    telegram.queued = [(429, RATE_LIMITED)]
    await notifier_for(telegram).send_test()  # succeeds on the second try
    assert len(telegram.messages) == 2
    assert telegram.times[1] - telegram.times[0] >= 0.95


async def test_persistent_rate_limit_gives_up(telegram: FakeTelegram) -> None:
    telegram.queued = [(429, RATE_LIMITED), (429, RATE_LIMITED)]
    with pytest.raises(NotificationError, match="HTTP 429"):
        await notifier_for(telegram).send_test()
    assert len(telegram.messages) == 2  # one retry, no more


async def test_unreasonable_retry_after_is_not_waited_for(telegram: FakeTelegram) -> None:
    telegram.queued = [(429, {**RATE_LIMITED, "parameters": {"retry_after": 3600}})]
    async with asyncio.timeout(2):
        with pytest.raises(NotificationError, match="HTTP 429"):
            await notifier_for(telegram).send_test()


async def test_messages_are_sent_one_at_a_time_and_spaced(telegram: FakeTelegram) -> None:
    notifier = notifier_for(telegram, min_interval=0.3)
    await asyncio.gather(*(notifier.send_change(NOTICE) for _ in range(3)))
    assert telegram.max_active == 1
    gaps = [b - a for a, b in zip(telegram.times, telegram.times[1:], strict=False)]
    assert len(gaps) == 2 and all(gap >= 0.28 for gap in gaps)


# --- Inside real checks ----------------------------------------------------


@pytest.fixture
def site() -> StubWebsite:
    return StubWebsite()


async def app_with(
    tmp_path: Path, site: StubWebsite, notifier: TelegramNotifier | None, **settings: Any
) -> FastAPI:
    return create_app(make_settings(tmp_path, **settings), fetcher=site, notifier=notifier)


async def client_for(app: FastAPI) -> AsyncClient:
    return AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test"
    )


async def wait_for(condition: Any, seconds: float = 5.0) -> None:
    """Poll until ``condition()`` is true. The notification runs in a background
    task that signals nothing, so polling is the simplest way to wait for it."""
    async with asyncio.timeout(seconds):
        while not condition():  # noqa: ASYNC110
            await asyncio.sleep(0.01)


async def test_only_changes_are_notified(
    tmp_path: Path, site: StubWebsite, telegram: FakeTelegram
) -> None:
    app = await app_with(tmp_path, site, notifier_for(telegram, base_url="http://127.0.0.1:3000"))
    async with app.router.lifespan_context(app), await client_for(app) as client:
        monitor = await create(client)
        assert (await check(client, monitor["id"]))["status"] == "baseline"
        assert (await check(client, monitor["id"]))["status"] == "unchanged"
        site.body = page("Version 2.0", "Stable release")
        assert (await check(client, monitor["id"]))["status"] == "changed"
        await wait_for(lambda: len(telegram.messages) == 1)
        # Later unchanged checks refer to the same saved version: no repeat message.
        assert (await check(client, monitor["id"]))["status"] == "unchanged"
        await asyncio.sleep(0.2)
        [change] = (await client.get(f"/api/monitors/{monitor['id']}/changes")).json()["items"]
    text = telegram.messages[0]["text"]
    assert f"/changes/{change['id']}" in text
    assert "Version 2.0" not in text  # never page content
    assert len(telegram.messages) == 1


async def test_failed_checks_are_not_notified(
    tmp_path: Path, site: StubWebsite, telegram: FakeTelegram
) -> None:
    from app.services.safe_fetcher import FetchError

    app = await app_with(tmp_path, site, notifier_for(telegram))
    async with app.router.lifespan_context(app), await client_for(app) as client:
        monitor = await create(client)
        await check(client, monitor["id"])
        site.error = FetchError("timeout", "The website did not respond in time")
        assert (await check(client, monitor["id"]))["status"] == "failed"
        await asyncio.sleep(0.2)
    assert telegram.messages == []


async def test_telegram_failure_never_affects_the_saved_change(
    tmp_path: Path,
    site: StubWebsite,
    telegram: FakeTelegram,
    caplog: pytest.LogCaptureFixture,
) -> None:
    telegram.status = 500
    telegram.body = {"ok": False, "description": "Internal Server Error"}
    app = await app_with(tmp_path, site, notifier_for(telegram))
    with caplog.at_level(logging.WARNING):
        async with app.router.lifespan_context(app), await client_for(app) as client:
            monitor = await create(client)
            await check(client, monitor["id"])
            site.body = page("Version 2.0")
            assert (await check(client, monitor["id"]))["status"] == "changed"
            await wait_for(lambda: "Telegram notification" in caplog.text)
            assert await count(app, ChangeEvent) == 1
            detail = (await client.get(f"/api/monitors/{monitor['id']}")).json()
            assert detail["last_status"] == "changed"
    assert "HTTP 500" in caplog.text
    assert_no_secret(caplog.text)


async def test_unreachable_telegram_logs_without_token(
    tmp_path: Path, site: StubWebsite, caplog: pytest.LogCaptureFixture
) -> None:
    notifier = TelegramNotifier(
        SecretStr(TOKEN), "42", api_base=f"http://127.0.0.1:{unused_port()}"
    )
    app = await app_with(tmp_path, site, notifier)
    with caplog.at_level(logging.DEBUG):
        async with app.router.lifespan_context(app), await client_for(app) as client:
            monitor = await create(client)
            await check(client, monitor["id"])
            site.body = page("Version 2.0")
            assert (await check(client, monitor["id"]))["status"] == "changed"
            await wait_for(lambda: "Could not reach Telegram" in caplog.text)
    assert_no_secret(caplog.text)


async def test_slow_telegram_does_not_delay_the_check(
    tmp_path: Path, site: StubWebsite, telegram: FakeTelegram
) -> None:
    telegram.gate = asyncio.Event()  # Telegram hangs until released
    app = await app_with(tmp_path, site, notifier_for(telegram))
    async with app.router.lifespan_context(app), await client_for(app) as client:
        monitor = await create(client)
        await check(client, monitor["id"])
        site.body = page("Version 2.0")
        async with asyncio.timeout(2):  # the check returns while Telegram still hangs
            assert (await check(client, monitor["id"]))["status"] == "changed"
        await asyncio.wait_for(telegram.received.wait(), 2)
        telegram.gate.set()


async def test_shutdown_does_not_hang_on_pending_notification(
    tmp_path: Path, site: StubWebsite, telegram: FakeTelegram
) -> None:
    telegram.gate = asyncio.Event()  # never released
    app = await app_with(tmp_path, site, notifier_for(telegram), shutdown_grace_seconds=0.2)
    async with asyncio.timeout(5):
        async with app.router.lifespan_context(app), await client_for(app) as client:
            monitor = await create(client)
            await check(client, monitor["id"])
            site.body = page("Version 2.0")
            await check(client, monitor["id"])
            await asyncio.wait_for(telegram.received.wait(), 2)
        # Leaving the lifespan cancelled the stuck notification.
    assert not app.state.check_runner._notifications
    telegram.gate.set()


# --- API -------------------------------------------------------------------


async def test_settings_when_not_configured(tmp_path: Path, site: StubWebsite) -> None:
    app = await app_with(tmp_path, site, None)
    async with app.router.lifespan_context(app), await client_for(app) as client:
        settings = (await client.get("/api/settings/notifications")).json()
        test = await client.post("/api/settings/notifications/telegram/test")
    assert settings == {"telegram_configured": False, "change_links_enabled": False}
    assert test.status_code == 409
    assert test.json()["code"] == "telegram_not_configured"


async def test_configured_from_settings_never_exposes_secrets(
    tmp_path: Path, site: StubWebsite
) -> None:
    app = await app_with(
        tmp_path,
        site,
        None,
        telegram_bot_token=TOKEN,
        telegram_chat_id="987654321",
        public_base_url="http://127.0.0.1:3000",
    )
    async with app.router.lifespan_context(app), await client_for(app) as client:
        response = await client.get("/api/settings/notifications")
        config = await client.get("/api/config")
    assert response.json() == {"telegram_configured": True, "change_links_enabled": True}
    for text in (response.text, config.text):
        assert_no_secret(text)
        assert "987654321" not in text


async def test_test_message_endpoint(
    tmp_path: Path, site: StubWebsite, telegram: FakeTelegram
) -> None:
    app = await app_with(tmp_path, site, notifier_for(telegram))
    async with app.router.lifespan_context(app), await client_for(app) as client:
        response = await client.post("/api/settings/notifications/telegram/test")
    assert response.status_code == 200
    assert response.json() == {"sent": True}
    assert telegram.messages[0]["text"] == TEST_MESSAGE


async def test_test_message_failure_is_502_without_token(
    tmp_path: Path, site: StubWebsite, telegram: FakeTelegram
) -> None:
    telegram.status = 400
    telegram.body = {"ok": False, "description": "Bad Request: chat not found"}
    app = await app_with(tmp_path, site, notifier_for(telegram))
    async with app.router.lifespan_context(app), await client_for(app) as client:
        response = await client.post("/api/settings/notifications/telegram/test")
    assert response.status_code == 502
    body = response.json()
    assert body["code"] == "telegram_rejected"
    assert "chat not found" in body["detail"]
    assert_no_secret(response.text)


async def test_message_uses_the_url_that_was_checked(
    tmp_path: Path, site: StubWebsite, telegram: FakeTelegram
) -> None:
    from sqlalchemy import select

    from app.db.models import CheckRun, CheckRunStatus

    app = await app_with(tmp_path, site, None)  # no automatic notifications
    async with app.router.lifespan_context(app), await client_for(app) as client:
        monitor = await create(client, "https://example.com/old")
        await check(client, monitor["id"])
        site.body = page("Version 2.0")
        await check(client, monitor["id"])
        # The URL is edited after the change was found, before the message goes out.
        patched = await client.patch(
            f"/api/monitors/{monitor['id']}", json={"url": "https://example.com/new"}
        )
        assert patched.status_code == 200
        async with app.state.sessionmaker() as session:
            run = await session.scalar(
                select(CheckRun).where(CheckRun.status == CheckRunStatus.CHANGED)
            )
        assert run is not None
        await app.state.check_runner._notify_change(notifier_for(telegram), run)
    text = telegram.messages[0]["text"]
    assert "https://example.com/old" in text
    assert "https://example.com/new" not in text


async def test_backlog_of_messages_is_capped(
    tmp_path: Path,
    site: StubWebsite,
    telegram: FakeTelegram,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services import checks

    monkeypatch.setattr(checks, "MAX_PENDING_NOTIFICATIONS", 1)
    telegram.gate = asyncio.Event()  # Telegram hangs: messages pile up
    app = await app_with(tmp_path, site, notifier_for(telegram))
    with caplog.at_level(logging.WARNING):
        async with app.router.lifespan_context(app), await client_for(app) as client:
            monitor = await create(client)
            await check(client, monitor["id"])
            for version in ("2", "3", "4"):
                site.body = page(f"Version {version}")
                assert (await check(client, monitor["id"]))["status"] == "changed"
            assert len(app.state.check_runner._notifications) == 1
            telegram.gate.set()
            await wait_for(lambda: not app.state.check_runner._notifications)
    assert len(telegram.messages) == 1
    assert caplog.text.count("too many messages waiting") == 2
