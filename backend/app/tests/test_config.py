from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from app.core.config import Settings


def make(**overrides: Any) -> Settings:
    # _env_file=None: ignore any developer .env so tests are deterministic.
    return Settings(_env_file=None, **overrides)


def test_defaults_are_loopback_only() -> None:
    settings = make()
    assert settings.bind_host == "127.0.0.1"
    assert settings.allow_network_bind is False
    assert settings.cors_allowed_origins == []
    assert settings.telegram_enabled is False


@pytest.mark.parametrize("host", ["0.0.0.0", "192.168.1.10", "::", "example.com"])  # noqa: S104
def test_non_loopback_bind_is_rejected_without_opt_in(host: str) -> None:
    with pytest.raises(ValidationError, match="not a loopback address"):
        make(bind_host=host)


def test_non_loopback_bind_allowed_with_explicit_opt_in() -> None:
    settings = make(bind_host="0.0.0.0", allow_network_bind=True)  # noqa: S104
    assert settings.bind_host == "0.0.0.0"  # noqa: S104


@pytest.mark.parametrize("host", ["127.0.0.1", "::1", "localhost"])
def test_loopback_hosts_accepted(host: str) -> None:
    assert make(bind_host=host).bind_host == host


def test_max_interval_below_min_is_rejected() -> None:
    with pytest.raises(ValidationError):
        make(min_check_interval_seconds=600, max_check_interval_seconds=300)


def test_min_interval_below_floor_is_rejected() -> None:
    with pytest.raises(ValidationError):
        make(min_check_interval_seconds=10)


def test_wildcard_cors_is_rejected() -> None:
    with pytest.raises(ValidationError, match="must not contain"):
        make(cors_allowed_origins=["*"])


TOKEN = "555000111:AAFakeTokenForTestsOnly_abcdefghijkl"


def test_telegram_requires_both_values() -> None:
    with pytest.raises(ValidationError, match="or neither"):
        make(telegram_bot_token=TOKEN)


def test_telegram_token_is_not_shown_in_repr() -> None:
    settings = make(telegram_bot_token=TOKEN, telegram_chat_id="42")
    assert TOKEN not in repr(settings)
    assert "FakeToken" not in repr(settings)
    assert settings.telegram_enabled is True


@pytest.mark.parametrize(
    "overrides",
    [
        {"telegram_bot_token": TOKEN},  # missing chat ID
        {"telegram_bot_token": TOKEN, "telegram_chat_id": "not a chat"},
        {"telegram_bot_token": TOKEN, "telegram_chat_id": "42", "max_check_interval_seconds": 1},
        {"telegram_bot_token": TOKEN + "!", "telegram_chat_id": "42"},  # bad format
    ],
)
def test_settings_errors_never_show_the_token(overrides: dict[str, object]) -> None:
    with pytest.raises(ValidationError) as caught:
        make(**overrides)
    text = str(caught.value) + repr(caught.value)
    assert "FakeToken" not in text
    assert "abcdefghijkl" not in text


@pytest.mark.parametrize("token", ["123:abc", "abc:" + "A" * 35, "123456789" + "A" * 35, " "])
def test_malformed_or_blank_telegram_tokens(token: str) -> None:
    if token.strip():
        with pytest.raises(ValidationError, match="BotFather"):
            make(telegram_bot_token=token, telegram_chat_id="42")
    else:
        assert make(telegram_bot_token=token).telegram_enabled is False


@pytest.mark.parametrize("chat_id", ["123456789", "-1001234567890", "@my_channel", " 42 "])
def test_valid_telegram_chat_ids(chat_id: str) -> None:
    settings = make(telegram_bot_token=TOKEN, telegram_chat_id=chat_id)
    assert settings.telegram_chat_id == chat_id.strip()


@pytest.mark.parametrize("chat_id", ["12a", "@abc", "https://t.me/x", "42; rm"])
def test_invalid_telegram_chat_ids(chat_id: str) -> None:
    with pytest.raises(ValidationError, match="APP_TELEGRAM_CHAT_ID"):
        make(telegram_bot_token=TOKEN, telegram_chat_id=chat_id)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("http://127.0.0.1:3000", "http://127.0.0.1:3000"),
        ("http://127.0.0.1:3000/", "http://127.0.0.1:3000"),
        ("https://monitor.home.lan/", "https://monitor.home.lan"),
        ("", None),
    ],
)
def test_public_base_url_is_normalized(value: str, expected: str | None) -> None:
    assert make(public_base_url=value).public_base_url == expected


@pytest.mark.parametrize(
    "value",
    ["ftp://x", "javascript:alert(1)", "127.0.0.1:3000", "http://u:p@host", "http://h/?a=1"],
)
def test_public_base_url_rejects_bad_values(value: str) -> None:
    with pytest.raises(ValidationError, match="APP_PUBLIC_BASE_URL"):
        make(public_base_url=value)


def test_env_example_file_is_valid() -> None:
    env_example = Path(__file__).resolve().parents[3] / ".env.example"
    settings = Settings(_env_file=env_example)
    assert settings.bind_host == "127.0.0.1"
    assert settings.min_check_interval_seconds == 300


def test_relative_database_path_resolves_from_repo_root() -> None:
    repo_root = Path(__file__).resolve().parents[3]
    settings = make(database_path="data/custom.db")
    assert settings.database_path == (repo_root / "data" / "custom.db").resolve()


def test_absolute_database_path_is_kept(tmp_path: Path) -> None:
    target = tmp_path / "x.db"
    assert make(database_path=str(target)).database_path == target


def test_chat_id_must_not_be_the_bots_own_id() -> None:
    with pytest.raises(ValidationError, match="bot's own ID") as caught:
        make(telegram_bot_token=TOKEN, telegram_chat_id=TOKEN.split(":")[0])
    assert "FakeToken" not in str(caught.value)
