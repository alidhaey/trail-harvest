"""Un fichero de ajedrez dañado no sustituye al bueno en ``backup`` ni en ``s3`` (B-024)."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import pytest

from trail_harvest import backup, s3
from trail_harvest.common import db

from .test_backup import make_data_dir
from .test_s3 import CONFIG, FakeStore

MONTH = "2026/03"
FICS_PGN = '[Event "FICS"]\n[FICSGamesDBGameNo "{0}"]\n[Date "2026.03.05"]\n\n1. e4 e5 2. Nf3 Nc6 1-0'


def _pgn(*ids: str) -> bytes:
    return "\n".join(FICS_PGN.format(i) + "\n" for i in ids).encode()


def _chesscom(*ids: str) -> bytes:
    return json.dumps({"games": [{"url": f"https://www.chess.com/game/live/{i}"} for i in ids]}).encode()


def _ndjson(*ids: str) -> bytes:
    return b"".join(json.dumps({"id": i}).encode() + b"\n" for i in ids)


SOURCES: dict[str, tuple[str, Any]] = {
    "lichess": (f"chess/lichess/yo/{MONTH}.ndjson", _ndjson),
    "chesscom": (f"chess/chesscom/yo/{MONTH}.json", _chesscom),
    "fics": (f"chess/fics/yo/{MONTH}.pgn", _pgn),
}


class Copy:
    """Una carpeta de datos con dos partidas por fuente, y su copia."""

    def __init__(self, tmp_path: Path, kind: str) -> None:
        self.kind, self.data, self.dest, self.store = kind, make_data_dir(tmp_path), tmp_path / "dest", FakeStore()
        conn = db.connect(db.db_path(self.data))
        with conn:
            conn.execute("DELETE FROM chess_games")
        for source, (rel, build) in SOURCES.items():
            (self.data / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.data / rel).write_bytes(build("101", "102"))
            prefix = "live/" if source == "chesscom" else ""
            self.add_game(conn, source, f"{prefix}101")
            self.add_game(conn, source, f"{prefix}102")
        conn.close()

    @staticmethod
    def add_game(conn: Any, source: str, game_id: str, raw: dict[str, Any] | None = None) -> None:
        record = db.ChessGameRecord(
            source=source, game_id=game_id, account="yo", played_at_utc="2026-03-05T20:15:00Z",
            white="yo", black="rival", my_color="white", result="1-0", my_result="win",
            speed="blitz", time_control="300", rated=True, variant="standard", eco=None,
            opening=None, my_rating=None, opp_rating=None, url=None, pgn=FICS_PGN.format(game_id), raw=raw or {},
            raw_path=SOURCES[source][0],
        )  # fmt: skip
        with conn:
            db.insert_chess_games(conn, [record])

    def run(self, **kw: Any) -> int:
        if self.kind == "backup":
            return backup.run_backup(self.data, self.dest, **kw)
        return s3.run_s3(self.data, CONFIG, consolidate_dir=self.data / "consolidate", store=self.store, **kw)

    def get(self, rel: str) -> bytes | None:
        if self.kind == "backup":
            path = self.dest / "files" / rel
            return path.read_bytes() if path.exists() else None
        return self.store.objects.get(f"files/{rel}")


@pytest.fixture(params=["backup", "s3"])
def copy(request: pytest.FixtureRequest, tmp_path: Path) -> Copy:
    return Copy(tmp_path, request.param)


@pytest.mark.parametrize("source", SOURCES)
@pytest.mark.parametrize("damage", ["empty", "one_less", "garbage", "cut"])
def test_damaged_file_does_not_replace_the_good_one(
    copy: Copy, source: str, damage: str, caplog: pytest.LogCaptureFixture
) -> None:
    rel, build = SOURCES[source]
    good = build("101", "102")
    assert copy.run() == 0
    bad = {"empty": b"", "one_less": build("101"), "garbage": b"\x00\xff<html>", "cut": good[:-12]}[damage]
    (copy.data / rel).write_bytes(bad)
    (copy.data / "logs/new.log").write_bytes(b"new")
    assert copy.run(dry_run=True) != 0
    for _ in range(2):  # sigue avisando hasta que se arregle
        caplog.clear()
        assert copy.run() == 1
        assert copy.get(rel) == good
        errors = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
        assert len(errors) == 2 and rel in errors[0] and "conserva la versión anterior" in errors[0]
    assert copy.get("logs/new.log") == b"new"  # lo demás se copia

    (copy.data / rel).write_bytes(build("101", "102", "103"))  # recuperado, y con una partida más
    assert copy.run() == 0
    assert copy.get(rel) == build("101", "102", "103")


def test_already_damaged_in_the_copy_is_said(copy: Copy, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    rel = SOURCES["lichess"][0]
    (copy.data / rel).write_bytes(_ndjson("101"))
    with monkeypatch.context() as m:  # una copia hecha antes de B-024
        for module in (backup, s3):
            m.setattr(module, "damaged_chess", lambda conn, data_dir: {})
        assert copy.run() == 0
    assert copy.run() == 1
    assert "en la copia está igual" in caplog.text


def test_damaged_and_never_copied(copy: Copy, caplog: pytest.LogCaptureFixture) -> None:
    rel = SOURCES["chesscom"][0]
    (copy.data / rel).write_bytes(b"{}")
    assert copy.run() == 1
    assert copy.get(rel) is None
    assert "tampoco está en la copia" in caplog.text


def test_game_added_while_copying_is_not_damage(copy: Copy, monkeypatch: pytest.MonkeyPatch) -> None:
    """La BD se copia antes: si una sync añade después una partida, el fichero tiene de más, no de menos."""
    assert copy.run() == 0
    rel, build = SOURCES["lichess"]
    module: Any = backup if copy.kind == "backup" else s3
    real = module.snapshot_db

    def snapshot_then_sync(source: Path, target: Path) -> None:
        real(source, target)
        (copy.data / rel).write_bytes(build("101", "102", "103"))
        conn = db.connect(db.db_path(copy.data))
        copy.add_game(conn, "lichess", "103")
        conn.close()

    monkeypatch.setattr(module, "snapshot_db", snapshot_then_sync)
    assert copy.run() == 0
    assert copy.get(rel) == build("101", "102", "103")


def test_gamebot_game_may_differ_from_its_file(copy: Copy) -> None:
    """La web sustituye las de GameBot: primero en el fichero y luego en la BD."""
    conn = db.connect(db.db_path(copy.data))
    with conn:
        conn.execute("DELETE FROM chess_games WHERE source = 'fics' AND game_id = '102'")
    copy.add_game(conn, "fics", "102", {"via": "gamebot"})
    conn.close()
    rel = SOURCES["fics"][0]
    (copy.data / rel).write_bytes(_pgn("101", "102").replace(b'"102"]\n[Date "2026.03.05"]', b'"102"]\n[Date "2026.03.06"]'))
    assert copy.run() == 0


def test_many_damaged_files_are_summed_up(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    backup.report_damaged({f"chess/{i}": "x" for i in range(5)}, lambda rel: False, lambda rel: False)
    assert len(caplog.records) == backup.MAX_MISSING + 1 and "5 ficheros" in caplog.text
