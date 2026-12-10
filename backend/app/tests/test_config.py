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


def test_telegram_requires_both_values() -> None:
    with pytest.raises(ValidationError, match="or neither"):
        make(telegram_bot_token="123:abc")


def test_telegram_token_is_not_shown_in_repr() -> None:
    settings = make(telegram_bot_token="123:secret-token", telegram_chat_id="42")
    assert "secret-token" not in repr(settings)
    assert settings.telegram_enabled is True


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
