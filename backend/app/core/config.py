"""Application configuration.

All settings come from environment variables (prefix ``APP_``) or a local ``.env``
file. They are validated once at startup: if a security-sensitive value is
invalid, the app refuses to start instead of running in an unsafe state.
"""

import ipaddress
import re
from functools import lru_cache
from pathlib import Path
from typing import Literal, Self
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Repository-root .env (backend/app/core/config.py -> parents[3] is the repo root).
_REPO_ROOT = Path(__file__).resolve().parents[3]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="APP_",
        env_file=_REPO_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",  # the shared .env also holds frontend variables
        # Never print submitted values in validation errors: they may include
        # the Telegram bot token.
        hide_input_in_errors=True,
    )

    # --- General ---------------------------------------------------------
    env: Literal["development", "production", "test"] = "development"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    # --- Network binding --------------------------------------------------
    # The app has no authentication, so it listens on loopback by default.
    bind_host: str = "127.0.0.1"
    bind_port: int = Field(default=8000, ge=1, le=65535)
    # Must be explicitly set to true to listen on a non-loopback address
    # (needed later inside a Docker container, which is itself not published).
    allow_network_bind: bool = False

    # Browser origins allowed by CORS. Empty by default because the browser
    # talks to the Next.js server, which forwards /api calls server-side.
    cors_allowed_origins: list[str] = Field(default_factory=list)

    # --- Storage ----------------------------------------------------------
    database_path: Path = _REPO_ROOT / "data" / "monitor.db"

    # --- Monitoring limits --------------------------------------------------
    min_check_interval_seconds: int = Field(default=300, ge=60)  # 5 minutes
    max_check_interval_seconds: int = Field(default=604_800, ge=60)  # 7 days
    # Automatic checks. Off only for tests or troubleshooting.
    scheduler_enabled: bool = True
    scheduler_poll_interval_seconds: int = Field(default=30, ge=5, le=600)
    # On shutdown, how long running checks may finish before being stopped
    # (stopped checks are recorded as "interrupted" and retried later).
    shutdown_grace_seconds: float = Field(default=10.0, ge=0, le=120)
    max_concurrent_checks: int = Field(default=4, ge=1, le=32)

    # --- Fetcher limits ---------------------------------------------------
    fetch_connect_timeout_seconds: float = Field(default=10.0, gt=0, le=60)
    fetch_total_timeout_seconds: float = Field(default=30.0, gt=0, le=120)
    fetch_max_redirects: int = Field(default=5, ge=0, le=10)
    fetch_max_response_bytes: int = Field(default=5 * 1024 * 1024, ge=1024, le=50 * 1024 * 1024)
    # Pause between requests to the same website (V2), so ChangeJo is never a
    # burden to a site, even when many monitors (or retries) point at it.
    fetch_host_spacing_seconds: float = Field(default=2.0, ge=0, le=60)
    max_extracted_text_chars: int = Field(default=500_000, ge=1_000, le=5_000_000)
    max_url_length: int = Field(default=2048, ge=64, le=8192)
    # Ports the fetcher may connect to. Keeps the app from being used to probe
    # arbitrary services (SSH, databases, ...) on public hosts.
    fetch_allowed_ports: list[int] = Field(default_factory=lambda: [80, 443, 8080, 8443])

    # --- CSS selector / XPath extraction (V2) -----------------------------
    # Each runs in a worker process that is stopped after this long, so a slow
    # expression on a large page cannot tie up the backend.
    extraction_timeout_seconds: float = Field(default=10.0, ge=0.1, le=120)
    # A check or preview fails if an expression matches more parts than this.
    extraction_max_matches: int = Field(default=1000, ge=1, le=100_000)

    # --- Optional Telegram notifications ----------------------------------
    telegram_bot_token: SecretStr | None = None
    telegram_chat_id: str | None = None
    # Base URL used to build links in notifications, e.g. http://127.0.0.1:3000
    public_base_url: str | None = None

    @field_validator("database_path")
    @classmethod
    def _resolve_database_path(cls, value: Path) -> Path:
        # A relative path means "relative to the repository root", regardless of
        # which directory the backend was started from.
        return value if value.is_absolute() else (_REPO_ROOT / value).resolve()

    @field_validator("telegram_bot_token")
    @classmethod
    def _check_telegram_token(cls, value: SecretStr | None) -> SecretStr | None:
        token = value.get_secret_value().strip() if value is not None else ""
        if not token:
            return None
        if not _TELEGRAM_TOKEN.fullmatch(token):
            # The message must never include the value itself.
            raise ValueError("APP_TELEGRAM_BOT_TOKEN does not look like a BotFather token")
        return SecretStr(token)

    @field_validator("telegram_chat_id")
    @classmethod
    def _check_telegram_chat_id(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        value = value.strip()
        if not _TELEGRAM_CHAT_ID.fullmatch(value):
            raise ValueError(
                "APP_TELEGRAM_CHAT_ID must be a numeric chat ID (e.g. 123456789 or "
                "-1001234567890) or a public @channelname"
            )
        return value

    @field_validator("public_base_url")
    @classmethod
    def _check_public_base_url(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        parts = urlsplit(value.strip())
        if (
            parts.scheme not in ("http", "https")
            or not parts.hostname
            or parts.username is not None
            or parts.query
            or parts.fragment
        ):
            raise ValueError(
                "APP_PUBLIC_BASE_URL must be an http(s) address such as http://127.0.0.1:3000"
            )
        return value.strip().rstrip("/")

    @model_validator(mode="after")
    def _check_consistency(self) -> Self:
        if self.max_check_interval_seconds < self.min_check_interval_seconds:
            raise ValueError(
                "APP_MAX_CHECK_INTERVAL_SECONDS must be >= APP_MIN_CHECK_INTERVAL_SECONDS"
            )
        if self.fetch_connect_timeout_seconds > self.fetch_total_timeout_seconds:
            raise ValueError(
                "APP_FETCH_CONNECT_TIMEOUT_SECONDS must be <= APP_FETCH_TOTAL_TIMEOUT_SECONDS"
            )
        if not self.allow_network_bind and not _is_loopback_host(self.bind_host):
            raise ValueError(
                f"APP_BIND_HOST={self.bind_host!r} is not a loopback address. This app has no "
                "authentication; set APP_ALLOW_NETWORK_BIND=true only if you understand the risk."
            )
        if not self.fetch_allowed_ports or any(
            not 1 <= port <= 65535 for port in self.fetch_allowed_ports
        ):
            raise ValueError("APP_FETCH_ALLOWED_PORTS must be a non-empty list of valid ports")
        if "*" in self.cors_allowed_origins:
            raise ValueError("APP_CORS_ALLOWED_ORIGINS must not contain '*'")
        if bool(self.telegram_bot_token) != bool(self.telegram_chat_id):
            raise ValueError("Set both APP_TELEGRAM_BOT_TOKEN and APP_TELEGRAM_CHAT_ID, or neither")
        if (
            self.telegram_bot_token is not None
            and self.telegram_chat_id is not None
            and self.telegram_chat_id == self.telegram_bot_token.get_secret_value().split(":")[0]
        ):
            # A common mix-up: the bot's own ID (from getMe, or the start of the
            # token). A bot can't message itself.
            raise ValueError(
                "APP_TELEGRAM_CHAT_ID is your bot's own ID. Use your personal chat ID "
                "instead: message your bot, then open "
                "https://api.telegram.org/bot<TOKEN>/getUpdates and copy the number "
                'after "chat":{"id":'
            )
        return self

    @property
    def telegram_enabled(self) -> bool:
        return self.telegram_bot_token is not None and self.telegram_chat_id is not None


# BotFather tokens look like "123456789:AAH..." (digits, colon, 30+ characters).
_TELEGRAM_TOKEN = re.compile(r"\d{3,20}:[A-Za-z0-9_-]{30,100}")
_TELEGRAM_CHAT_ID = re.compile(r"-?\d{1,20}|@[A-Za-z][A-Za-z0-9_]{4,31}")


def _is_loopback_host(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


@lru_cache
def get_settings() -> Settings:
    """Load settings once and reuse them (cached for the process lifetime)."""
    return Settings()
