"""Resumen de lo nuevo y del total en las notificaciones (F-052)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from trail_harvest import cli, notify
from trail_harvest.common import db
from trail_harvest.config import Config, ConfigError, NotifyConfig, parse_config
from trail_harvest.summary import known_ids, summarize

from .test_notify import TELEGRAM, FakeTelegram, telegram  # noqa: F401 - fixture
from .test_sync_all import FakeCollectors, _run

T = "2026-01-01T00:00:00Z"


def _insert(data_dir: Path, table: str, **values: Any) -> None:
    conn = db.connect(db.db_path(data_dir))
    db.migrate(conn)
    with conn:
        marks = ", ".join("?" * len(values))
        conn.execute(f"INSERT INTO {table} ({', '.join(values)}) VALUES ({marks})", tuple(values.values()))
    conn.close()


def _activity(data_dir: Path, id_: str, km: float | None, minutes: float, source: str = "garmin", **kw: Any) -> None:
    row = {"status": "done", "summary_json": "{}", "first_seen_at": T, **kw}
    distance = None if km is None else km * 1000
    _insert(data_dir, "activities", source=source, activity_id=id_, distance_m=distance, duration_s=minutes * 60, **row)


def _game(data_dir: Path, n: int, result: str | None, rating: int | None, diff: int | None = None, **kw: Any) -> None:
    row = {
        "source": "chesscom",
        "account": "yo",
        "my_color": "white",
        "speed": "blitz",
        "variant": "standard",
        "rated": 1,
        "fetched_at": T,
        "raw_json": json.dumps({"players": {"white": {"ratingDiff": diff}}}),
        **kw,
    }
    played = f"2026-01-{n:02d}T10:00:00Z"
    _insert(data_dir, "chess_games", game_id=str(n), played_at_utc=played, my_result=result, my_rating=rating, **row)


def test_activities(data_dir: Path) -> None:
    _activity(data_dir, "1", 1500, 60 * 1200)
    before = known_ids(data_dir, "garmin")
    assert summarize(data_dir, "garmin", before) == ()
    _activity(data_dir, "2", 15.7, 47)
    _activity(data_dir, "3", 10, 30)
    _activity(data_dir, "4", 99, 99, status="error")  # sin descargar: no cuenta
    assert summarize(data_dir, "garmin", before) == (
        "+2 actividades · 25,7 km · 1 h 17 min",
        "Total: 3 actividades · 1.526 km · 1.201 h",
    )


def test_activity_without_distance(data_dir: Path) -> None:
    _activity(data_dir, "1", None, 30)
    assert summarize(data_dir, "garmin", frozenset()) == (
        "+1 actividad · 30 min",
        "Total: 1 actividad · 30 min",
    )


def test_strava_skips_activities_already_in_garmin(data_dir: Path) -> None:
    _activity(data_dir, "g", 10, 60)
    _activity(data_dir, "s", 10, 60, source="strava")
    _insert(
        data_dir,
        "activity_links",
        source="strava",
        activity_id="s",
        linked_source="garmin",
        linked_activity_id="g",
        method="external_id",
        created_at=T,
    )
    assert summarize(data_dir, "strava", frozenset()) == ()


def test_chesscom_rating_is_the_one_after_the_game(data_dir: Path) -> None:
    _game(data_dir, 1, "win", 1499)
    before = known_ids(data_dir, "chesscom")
    _game(data_dir, 2, "loss", 1491)
    _game(data_dir, 3, "loss", 1483)
    _game(data_dir, 4, "win", 1491)
    assert summarize(data_dir, "chesscom", before) == (
        "+3 partidas · 1 victoria, 2 derrotas, 0 tablas · blitz 1499 → 1491 (−8)",
        "Total: 4 partidas · 2 victorias (+1), 2 derrotas (+2), 0 tablas",
    )


def test_lichess_rating_is_the_one_before_the_game(data_dir: Path) -> None:
    _game(data_dir, 1, "loss", 1759, -13, source="lichess")
    before = known_ids(data_dir, "lichess")
    _game(data_dir, 2, "loss", 1746, -16, source="lichess")
    _game(data_dir, 3, "win", 1730, 20, source="lichess")
    assert summarize(data_dir, "lichess", before)[0].endswith("blitz 1746 → 1750 (+4)")


def test_fics_has_no_rating_after_the_last_game(data_dir: Path) -> None:
    _game(data_dir, 1, "draw", 1320, source="fics")
    new, _ = summarize(data_dir, "fics", frozenset())
    assert new == "+1 partida · 0 victorias, 0 derrotas, 1 tablas"


def test_rating_per_speed_and_when_it_is_left_out(data_dir: Path) -> None:
    _game(data_dir, 5, "win", 1500)
    before = known_ids(data_dir, "chesscom")
    _game(data_dir, 1, "win", 1400)  # anterior a lo guardado: no dice cómo ha cambiado
    _game(data_dir, 6, "win", 1600, speed="rapid")  # la primera de su ritmo
    _game(data_dir, 7, "win", 1700, speed="correspondence")
    _game(data_dir, 8, "win", 1550, rated=0)
    new, _ = summarize(data_dir, "chesscom", before)
    assert new == "+4 partidas · 4 victorias, 0 derrotas, 0 tablas · rapid 1600"


def test_health_has_no_summary(data_dir: Path) -> None:
    assert summarize(data_dir, "garmin-health", known_ids(data_dir, "garmin-health")) == ()


class Downloads(FakeCollectors):
    """Chess.com «descarga» una partida y Garmin deja otra actividad sin descargar."""

    def __init__(self, data_dir: Path) -> None:
        super().__init__()
        self.data_dir = data_dir

    def _main(self, source: str) -> cli.Main:
        def main(argv: list[str]) -> int:
            run = {"started_at": T, "mode": "sync", "args_json": "{}"}
            if source == "chesscom":
                _game(self.data_dir, 1, "win", 1500)
                _insert(self.data_dir, "sync_runs", source=source, found=1, downloaded=1, failed=0, **run)
            if source == "garmin":
                _activity(self.data_dir, "1", 10, 60)
                _insert(self.data_dir, "sync_runs", source=source, found=2, downloaded=1, failed=1, **run)
                return 1
            return 0

        return main


@pytest.mark.parametrize("enabled", [True, False])
def test_sync_message(data_dir: Path, telegram: FakeTelegram, enabled: bool) -> None:  # noqa: F811
    notify.save_credentials("telegram", TELEGRAM)
    config = Config(notify=NotifyConfig(summary=enabled, verify_days=0))
    _run(["sync", "garmin", "chesscom", "fics", "--data-dir", str(data_dir)], config, Downloads(data_dir))
    lines = telegram.sent[0].splitlines()[2:]
    if enabled:
        assert lines == [
            "✗ garmin: con fallos (se reintentarán) · 2 nuevas, 1 descargadas, 1 fallidas",
            "   +1 actividad · 10,0 km · 1 h 00 min",
            "   Total: 1 actividad · 10 km · 1 h",
            "✓ chesscom: ok",
            "   +1 partida · 1 victoria, 0 derrotas, 0 tablas · blitz 1500",
            "   Total: 1 partida · 1 victoria (+1), 0 derrotas, 0 tablas",
            "✓ fics: ok",
        ]
    else:
        assert lines[1:] == ["✓ chesscom: ok · 1 nuevas, 1 descargadas", "✓ fics: ok"]


@pytest.mark.parametrize("broken", ["known_ids", "summarize"])
def test_a_broken_summary_does_not_stop_the_notification(
    data_dir: Path,
    telegram: FakeTelegram,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    broken: str,
) -> None:
    def fail(*args: object) -> None:
        raise ValueError

    monkeypatch.setattr(cli, broken, fail)
    notify.save_credentials("telegram", TELEGRAM)
    config = Config(notify=NotifyConfig(summary=True, verify_days=0))
    assert _run(["sync", "chesscom", "--data-dir", str(data_dir)], config, Downloads(data_dir)) == 0
    assert telegram.sent[0].splitlines()[2:] == ["✓ chesscom: ok · 1 nuevas, 1 descargadas"]


def test_config() -> None:
    assert parse_config({}).notify.summary is False
    assert parse_config({"notify": {"summary": True}}).notify.summary is True
    with pytest.raises(ConfigError, match="summary"):
        parse_config({"notify": {"summary": "sí"}})
