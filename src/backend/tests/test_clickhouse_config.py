"""Environment contract of the optional ClickHouse store."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

import pytest

from tinvest.clickhouse import config as ch_config
from tinvest.clickhouse.config import (
    DEFAULT_CONNECT_TIMEOUT,
    DEFAULT_DATABASE,
    DEFAULT_PORT,
    DEFAULT_READ_TIMEOUT,
    DEFAULT_USER,
    ClickHouseSettings,
    clickhouse_settings,
)


def test_no_host_disables_the_store() -> None:
    assert clickhouse_settings() is None


def test_whitespace_host_disables_the_store(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TINVEST_CLICKHOUSE_HOST", "   ")
    assert clickhouse_settings() is None


def test_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TINVEST_CLICKHOUSE_HOST", " clickhouse ")
    settings = clickhouse_settings()

    assert settings is not None
    assert settings.host == "clickhouse"
    assert settings.port == DEFAULT_PORT
    assert settings.user == DEFAULT_USER
    assert settings.password == ""
    assert settings.database == DEFAULT_DATABASE
    assert settings.secure is False
    assert settings.required is False
    assert settings.connect_timeout == DEFAULT_CONNECT_TIMEOUT
    assert settings.send_receive_timeout == DEFAULT_READ_TIMEOUT


def test_all_values_are_read(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TINVEST_CLICKHOUSE_HOST", "ch.example")
    monkeypatch.setenv("TINVEST_CLICKHOUSE_PORT", "9440")
    monkeypatch.setenv("TINVEST_CLICKHOUSE_USER", "tinvest")
    monkeypatch.setenv("TINVEST_CLICKHOUSE_PASSWORD", "secret")
    monkeypatch.setenv("TINVEST_CLICKHOUSE_DB", "analytics")
    monkeypatch.setenv("TINVEST_CLICKHOUSE_SECURE", "1")
    monkeypatch.setenv("TINVEST_CLICKHOUSE_REQUIRED", "true")
    monkeypatch.setenv("TINVEST_CLICKHOUSE_CONNECT_TIMEOUT", "2.5")
    monkeypatch.setenv("TINVEST_CLICKHOUSE_READ_TIMEOUT", "60")

    settings = clickhouse_settings()

    assert settings is not None
    assert settings.port == 9440
    assert settings.user == "tinvest"
    assert settings.password == "secret"
    assert settings.database == "analytics"
    assert settings.secure is True
    assert settings.required is True
    assert settings.connect_timeout == 2.5
    assert settings.send_receive_timeout == 60.0
    assert settings.endpoint == "https://ch.example:9440"


def test_password_never_reaches_repr_or_logs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TINVEST_CLICKHOUSE_HOST", "ch")
    monkeypatch.setenv("TINVEST_CLICKHOUSE_PASSWORD", "super-secret")

    settings = clickhouse_settings()

    assert settings is not None
    assert "super-secret" not in repr(settings)
    assert "super-secret" not in str(settings)
    assert "super-secret" not in settings.describe()
    assert "***" in repr(settings)


@pytest.mark.parametrize("value", ["0", "-1", "abc", "70000"])
def test_invalid_port_raises(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("TINVEST_CLICKHOUSE_HOST", "ch")
    monkeypatch.setenv("TINVEST_CLICKHOUSE_PORT", value)
    with pytest.raises(ValueError, match="TINVEST_CLICKHOUSE_PORT"):
        clickhouse_settings()


@pytest.mark.parametrize("name", ["TINVEST_CLICKHOUSE_SECURE", "TINVEST_CLICKHOUSE_REQUIRED"])
def test_invalid_boolean_raises(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    monkeypatch.setenv("TINVEST_CLICKHOUSE_HOST", "ch")
    monkeypatch.setenv(name, "maybe")
    with pytest.raises(ValueError, match=name):
        clickhouse_settings()


@pytest.mark.parametrize("value", ["bad-name", "1bad", "with space", "quote`"])
def test_invalid_database_name_raises(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("TINVEST_CLICKHOUSE_HOST", "ch")
    monkeypatch.setenv("TINVEST_CLICKHOUSE_DB", value)
    with pytest.raises(ValueError, match="TINVEST_CLICKHOUSE_DB"):
        clickhouse_settings()


def test_empty_database_falls_back_to_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TINVEST_CLICKHOUSE_HOST", "ch")
    monkeypatch.setenv("TINVEST_CLICKHOUSE_DB", "  ")
    settings = clickhouse_settings()
    assert settings is not None
    assert settings.database == DEFAULT_DATABASE


@pytest.mark.parametrize(
    "name",
    ["TINVEST_CLICKHOUSE_CONNECT_TIMEOUT", "TINVEST_CLICKHOUSE_READ_TIMEOUT"],
)
def test_invalid_timeout_raises(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    monkeypatch.setenv("TINVEST_CLICKHOUSE_HOST", "ch")
    monkeypatch.setenv(name, "0")
    with pytest.raises(ValueError, match=name):
        clickhouse_settings()


def test_dotenv_is_not_read_when_the_process_sets_a_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[int] = []
    monkeypatch.setattr(ch_config, "load_dotenv", lambda *a, **k: calls.append(1))
    monkeypatch.setenv("TINVEST_CLICKHOUSE_HOST", "ch")

    assert clickhouse_settings() is not None
    assert calls == []


def test_dotenv_is_a_fallback_when_the_process_is_silent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / ".env").write_text("TINVEST_CLICKHOUSE_HOST=from-dotenv\n", encoding="utf-8")
    monkeypatch.setattr(ch_config, "project_root", lambda: tmp_path)
    monkeypatch.setattr(
        ch_config,
        "load_dotenv",
        lambda *a, **k: os.environ.__setitem__("TINVEST_CLICKHOUSE_HOST", "from-dotenv"),
    )

    settings = clickhouse_settings()

    assert settings is not None
    assert settings.host == "from-dotenv"


def test_explicit_settings_dataclass_defaults() -> None:
    settings = ClickHouseSettings(host="h")
    assert settings.endpoint == "http://h:8123"
    assert settings.describe() == "http://h:8123/tinvest as default"


def test_importing_publish_does_not_import_the_driver() -> None:
    backend = Path(__file__).resolve().parents[1]
    env = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith("TINVEST_CLICKHOUSE_")
    }
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys, tinvest.clickhouse.publish; "
            "assert 'clickhouse_connect' not in sys.modules, 'driver imported eagerly'",
        ],
        cwd=backend,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
