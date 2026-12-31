"""Fallos que no avisaban y recordatorio de ``verify`` (F-054)."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from trail_harvest import cli, notify, verify
from trail_harvest.config import ConfigError, NotifyConfig, parse_config
from trail_harvest.notify import SourceOutcome

NOW = datetime(2027, 1, 31, 12, tzinfo=UTC)


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, str, str]]:
    out: list[tuple[Any, str, str]] = []

    def fake(channels: Any, subject: str, body: str) -> list[str]:
        out.append((channels, subject, body))
        return []

    monkeypatch.setattr(notify, "send_all", fake)
    for channel in ("telegram", "email"):
        notify.save_credentials(channel, {"x": "y"})
    return out


def _config(tmp_path: Path, text: str = "") -> Path:
    path = tmp_path / "config.toml"
    (tmp_path / "data").mkdir(exist_ok=True)
    path.write_text(f'data_dir = "{tmp_path / "data"}"\n{text}', encoding="utf-8")
    return path


# ---- consolidate ---------------------------------------------------------------- #


@pytest.mark.parametrize("result", [1, RuntimeError("vaya")])
def test_consolidate_failure_is_notified(
    tmp_path: Path, sent: list[Any], monkeypatch: pytest.MonkeyPatch, result: Any
) -> None:
    def fake(*args: Any, **kw: Any) -> int:
        if isinstance(result, Exception):
            raise result
        logging.getLogger("trail_harvest.consolidate").error("chess.pgn no se sustituye: vaya")
        return int(result)

    monkeypatch.setattr("trail_harvest.consolidate.run.run_consolidate", fake)
    config = _config(tmp_path, '[notify]\nwhen = "failures"\nchannels = ["email"]\n')
    assert cli.main(["consolidate", "--config", str(config)]) == 1
    [(channels, subject, body)] = sent
    assert channels == ("email",) and "consolidación" in subject and "vaya" in body


def test_consolidate_unusable_directory_is_notified(tmp_path: Path, sent: list[Any]) -> None:
    config = _config(tmp_path, 'consolidate_dir = "garmin"\n')
    assert cli.main(["consolidate", "--config", str(config)]) == 2
    assert "ahí escribe sync" in sent[0][2]


@pytest.mark.parametrize(("code", "extra"), [(0, []), (1, ["--dry-run"])])
def test_consolidate_not_notified(
    tmp_path: Path, sent: list[Any], monkeypatch: pytest.MonkeyPatch, code: int, extra: list[str]
) -> None:
    monkeypatch.setattr("trail_harvest.consolidate.run.run_consolidate", lambda *a, **kw: code)
    assert cli.main(["consolidate", "--config", str(_config(tmp_path)), *extra]) == code
    assert sent == []


# ---- configuración -------------------------------------------------------------- #


@pytest.mark.parametrize("text", ["sources = [\n", "[garmin]\nformats = 3.5\nnoexiste = 1\n", "[notify]\nwhen = 1\n"])
def test_bad_config_is_notified_by_every_channel(tmp_path: Path, sent: list[Any], text: str) -> None:
    assert cli.main(["sync", "--all", "--config", str(_config(tmp_path, text))]) == 2
    [(channels, subject, body)] = sent
    assert channels == ("telegram", "email") and "configuración" in subject and "No se ha sincronizado nada" in body


@pytest.mark.parametrize("argv", [["sync", "--all", "--dry-run"], ["sync", "garmin"], ["consolidate"], ["s3"]])
def test_bad_config_not_notified(tmp_path: Path, sent: list[Any], argv: list[str]) -> None:
    assert cli.main([*argv, "--config", str(_config(tmp_path, "sources = [\n"))]) == 2
    assert sent == []


# ---- recordatorio de verify ------------------------------------------------------ #


@pytest.mark.parametrize(
    ("days", "last", "expected"),
    [
        (30, None, "Aún no consta"),
        (30, 30, ""),
        (30, 31, "Hace 31 días"),
        (7, 8, "Hace 8 días"),
        (0, None, ""),
        (0, 400, ""),
    ],
)
def test_reminder(days: int, last: int | None, expected: str) -> None:
    when = None if last is None else NOW - timedelta(days=last)
    text = notify.verify_reminder(NotifyConfig(verify_days=days), when, NOW)
    assert expected in text and bool(text) == bool(expected)


def test_reminder_is_added_but_does_not_cause_a_notice(sent: list[Any]) -> None:
    quiet, news = SourceOutcome("garmin", 0, 0, "ok"), SourceOutcome("garmin", 0, 1, "ok")
    assert not notify.notify_sync(NotifyConfig(), [quiet], "ℹ toca verify") and sent == []
    assert notify.notify_sync(NotifyConfig(), [news], "ℹ toca verify")
    assert sent[0][2].endswith("ℹ toca verify") and "fallos" not in sent[0][1]


def test_date_is_kept_for_each_folder(tmp_path: Path) -> None:
    a, b = tmp_path / "a", tmp_path / "b"
    assert verify.last_verified(a) is None
    verify.record_verified(a, NOW)
    verify.record_verified(b, NOW + timedelta(days=1))
    assert verify.last_verified(a) == NOW and verify.last_verified(b) == NOW + timedelta(days=1)
    for bad in ("[]", "{", f'{{"{a}": "ayer"}}', f'{{"{a}": 3}}'):
        verify.STATE_FILE.expanduser().write_text(bad)
        assert verify.last_verified(a) is None


@pytest.mark.parametrize("value", [-1, True, "30", 1.5])
def test_bad_days(value: Any) -> None:
    with pytest.raises(ConfigError, match="verify_days"):
        parse_config({"notify": {"verify_days": value}})
