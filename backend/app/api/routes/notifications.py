"""Notification settings: status (no secrets) and a test message.

Telegram is configured only through environment variables
(APP_TELEGRAM_BOT_TOKEN, APP_TELEGRAM_CHAT_ID, APP_PUBLIC_BASE_URL). The API
never returns the token or chat ID; it only says whether Telegram is set up.
"""

from fastapi import APIRouter
from pydantic import BaseModel

from app.api.deps import NotifierDep, SettingsDep
from app.api.schemas.errors import ErrorResponse
from app.services.errors import ServiceError
from app.services.notifications import NotificationError

router = APIRouter(prefix="/settings/notifications", tags=["notifications"])


class NotificationSettings(BaseModel):
    telegram_configured: bool
    # Whether messages include a link to the change page.
    change_links_enabled: bool


class TestResult(BaseModel):
    sent: bool


class TelegramNotConfiguredError(ServiceError):
    status_code = 409
    code = "telegram_not_configured"

    def __init__(self) -> None:
        super().__init__(
            "Telegram is not configured. Set APP_TELEGRAM_BOT_TOKEN and APP_TELEGRAM_CHAT_ID."
        )


class TelegramSendError(ServiceError):
    status_code = 502  # the problem is at Telegram's end (or the way there)

    def __init__(self, error: NotificationError) -> None:
        super().__init__(error.message)
        self.code = error.code


@router.get("", response_model=NotificationSettings)
async def get_notification_settings(
    settings: SettingsDep, notifier: NotifierDep
) -> NotificationSettings:
    """Whether Telegram is configured. Never includes the token or chat ID."""
    return NotificationSettings(
        telegram_configured=notifier is not None,
        change_links_enabled=notifier is not None and settings.public_base_url is not None,
    )


@router.post(
    "/telegram/test",
    response_model=TestResult,
    responses={
        409: {"model": ErrorResponse, "description": "Telegram is not configured"},
        502: {"model": ErrorResponse, "description": "Telegram could not be reached or refused"},
    },
)
async def send_test_notification(notifier: NotifierDep) -> TestResult:
    """Send a test message to the configured Telegram chat."""
    if notifier is None:
        raise TelegramNotConfiguredError()
    try:
        await notifier.send_test()
    except NotificationError as exc:
        raise TelegramSendError(exc) from None
    return TestResult(sent=True)
