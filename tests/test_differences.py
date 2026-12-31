"""Lo guardado que no coincide con lo que dice la web (F-058). Sin red."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from trail_harvest import cli, notify
from trail_harvest.common import db, differences
from trail_harvest.common.differences import Difference, moves
from trail_harvest.config import Config, NotifyConfig

from .chesscom_fakes import ME, FakeChesscom, cc_game, run_chesscom
from .fics_fakes import FakeFics, fics_game, run_fics
from .lichess_fakes import FakeLichess, run_lichess
from .lichess_fakes import game as li_game
from .test_notify import TELEGRAM, FakeTelegram


def pending(data_dir: Path, source: str) -> dict[str, str]:
    conn = db.connect(db.db_path(data_dir), readonly=True)
    try:
        return differences.pending(conn, source)
    finally:
        conn.close()


def stored_pgn(data_dir: Path, source: str) -> str:
    conn = db.connect(db.db_path(data_dir), readonly=True)
    try:
        return conn.execute("SELECT pgn FROM chess_games WHERE source = ?", (source,)).fetchone()[0]
    finally:
        conn.close()


def test_moves_ignores_everything_else() -> None:
    a = '[Event "x"]\n[Result "1-0"]\n\n1. e4 {[%clk 0:03:00]} 1... e5 $1 2. Nf3 {ojo} 1-0\n'
    assert moves(a) == ["e4", "e5", "Nf3"]
    assert moves("1. e4 e5 2. Nf3 *") == moves(a)
    assert moves(None) == []


# ---- recolectores ----------------------------------------------------------------- #


def test_chesscom_other_result_keeps_the_stored_game_everywhere(data_dir: Path) -> None:
    source = FakeChesscom([cc_game(1, "2026-03-02T19:30:00Z")])
    run_chesscom(data_dir, source, now="2026-03-15T12:00:00Z")
    assert pending(data_dir, "chesscom") == {}

    source.games = [
        cc_game(1, "2026-03-02T19:30:00Z", white_result="resigned", black_result="win"),
        cc_game(2, "2026-03-16T19:30:00Z"),
    ]
    result = run_chesscom(data_dir, source, now="2026-03-17T12:00:00Z")

    assert (result.exit_code, result.found) == (0, 1)
    assert pending(data_dir, "chesscom") == {"live/1": "partida live/1 (2026-03-02) · cambios: el resultado"}
    games = json.loads((data_dir / f"chess/chesscom/{ME}/2026/03.json").read_bytes())["games"]
    assert [g["white"]["result"] for g in games] == ["win", "win"]  # en el fichero, también la guardada
    assert '[Result "1-0"]' in stored_pgn(data_dir, "chesscom")
    assert run_chesscom(data_dir, source, now="2026-03-18T12:00:00Z").files_written == 0


def test_chesscom_renamed_rival_or_extra_data_is_not_a_difference(data_dir: Path) -> None:
    source = FakeChesscom([cc_game(1, "2026-03-02T19:30:00Z")])
    run_chesscom(data_dir, source, now="2026-03-15T12:00:00Z")
    source.games = [cc_game(1, "2026-03-02T19:30:00Z", black="OtroNombre") | {"accuracies": {"white": 90.1}}]
    run_chesscom(data_dir, source, now="2026-03-17T12:00:00Z")
    assert pending(data_dir, "chesscom") == {}


def test_chesscom_missing_games_say_why(data_dir: Path) -> None:
    source = FakeChesscom([cc_game(1, "2026-03-02T19:30:00Z"), cc_game(2, "2026-03-03T19:30:00Z")])
    run_chesscom(data_dir, source, now="2026-03-15T12:00:00Z")
    lost = source.games.pop()
    run_chesscom(data_dir, source, now="2026-03-17T12:00:00Z")
    assert pending(data_dir, "chesscom") == {"mes 2026/03": "2026/03: faltan 1 partidas que ya tenías"}
    source.broken_months.add("2026/03")  # ilegible: no dice nada, no se olvida
    run_chesscom(data_dir, source, now="2026-03-18T12:00:00Z")
    assert "mes 2026/03" in pending(data_dir, "chesscom")
    source.broken_months.clear()
    source.games.append(lost)
    run_chesscom(data_dir, source, now="2026-03-19T12:00:00Z")
    assert pending(data_dir, "chesscom") == {}


def test_fics_moves_or_anything_else_in_the_pgn(data_dir: Path) -> None:
    game = fics_game(1, "2026.03.10 15:34:00")
    source = FakeFics({2026: [game]})
    run_fics(data_dir, source, now="2026-03-15T12:00:00Z")
    source.games[2026] = [game.replace("Nc6", "d6")]
    run_fics(data_dir, source, now="2026-03-17T12:00:00Z")
    assert pending(data_dir, "fics") == {"1": "partida 1 (2026-03-10) · cambios: las jugadas"}
    source.games[2026] = [game.replace("00:00:07", "00:00:09")]
    run_fics(data_dir, source, now="2026-03-19T12:00:00Z")
    assert pending(data_dir, "fics") == {"1": "partida 1 (2026-03-10) · cambios: otro dato del PGN"}


def test_lichess_full_finds_the_difference(data_dir: Path) -> None:
    source = FakeLichess([li_game("aaaaaaaa", "2026-03-02T19:30:00Z")])
    run_lichess(data_dir, source)
    source.games[0]["rated"] = not source.games[0]["rated"]
    run_lichess(data_dir, source, full=True)
    assert list(pending(data_dir, "lichess").values()) == ["partida aaaaaaaa (2026-03-02) · cambios: si es puntuable"]


# ---- una sola vez, y el aviso ------------------------------------------------------- #


def test_each_difference_is_notified_once(data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    telegram = FakeTelegram(monkeypatch)
    notify.save_credentials("telegram", TELEGRAM)
    found: dict[str, Difference] = {}

    def fake(argv: list[str]) -> int:
        conn = db.connect(db.db_path(data_dir))
        db.migrate(conn)
        with conn:
            differences.record(conn, "fics", ["1", "2"], found)
        conn.close()
        return 0

    def sync() -> list[str]:
        telegram.calls.clear()
        args = cli.build_parser().parse_args(["sync", "fics", "--data-dir", str(data_dir)])
        config = Config(notify=NotifyConfig(when="failures"))
        assert cli.run_all(args, config, {"fics": (fake, lambda argv: argv)}) == 0
        return telegram.sent

    assert sync() == []
    found["1"] = Difference("a", "partida 1: cambia el resultado")
    telegram.refuse = "chat not found"
    sync()  # no llega: se vuelve a intentar
    telegram.refuse = None
    [message] = sync()
    assert "datos distintos en fics" in message and "partida 1: cambia el resultado" in message
    assert "fallos" not in message
    assert sync() == []  # ya avisada
    found["1"] = Difference("b", "partida 1: cambia la fecha")  # la web lo cambia otra vez
    assert "cambia la fecha" in sync()[0]
    found.clear()  # vuelve a coincidir: se olvida
    assert sync() == []
    found["1"] = Difference("b", "partida 1: cambia la fecha")
    assert len(sync()) == 1


def test_long_list_is_cut() -> None:
    outcome = notify.SourceOutcome("fics", 0, 0, "ok", differences=tuple(f"partida {n}" for n in range(9)))
    body = notify.build_message([outcome])[1]
    assert "partida 4" in body and "partida 5" not in body and "… y 4 más" in body
