"""FICS, respaldo por GameBot (F-032): cliente telnet (history/next, examine,
moves, comprobaciones), PGN montado, respaldo cuando la web no responde y
sustitución por la versión de la web cuando vuelve. Sin red."""

from __future__ import annotations

import json
import logging
import sqlite3
from pathlib import Path

import pytest

from trail_harvest.collectors.fics import client
from trail_harvest.collectors.fics.client import GameBotError, ServerError, parse_history, parse_moves
from trail_harvest.collectors.fics.models import FicsGame, gamebot_start_to_utc, utc_to_server_time
from trail_harvest.collectors.fics.sync import EXIT_OK, EXIT_TEMPFAIL
from trail_harvest.common import chess, db

from .fics_fakes import ME, FakeFics, FakeGameBotServer, fics_game, gb_game, run_fics

MOVES = ["e4", "e5", "Nf3", "Nc6", "Bb5"]


def _rows(data_dir: Path) -> dict[str, sqlite3.Row]:
    conn = db.connect(db.db_path(data_dir), readonly=True)
    rows = {r["game_id"]: r for r in conn.execute("SELECT * FROM chess_games WHERE source = 'fics'")}
    conn.close()
    return rows


# ---- utilidades ------------------------------------------------------------------ #


def test_start_time_and_server_time() -> None:
    assert gamebot_start_to_utc("Tue Mar 10, 12:52 PDT 2026") == "2026-03-10T19:52:00Z"
    assert gamebot_start_to_utc("Sun Dec 21,  5:04 PST 2025") == "2025-12-21T13:04:00Z"
    assert gamebot_start_to_utc("Sun Dec 21, 08:04 EST 2025") == "2025-12-21T13:04:00Z"
    assert gamebot_start_to_utc("Sun Dec 21, 08:04 XYZ 2025") is None
    assert gamebot_start_to_utc("basura") is None
    # Inverso de la hora del servidor: Este desde 2014-12-05, Pacífico antes
    assert utc_to_server_time("2026-03-10T19:52:00Z") == ("2026.03.10", "15:52:00")
    assert utc_to_server_time("2014-06-01T19:00:00Z") == ("2014.06.01", "12:00:00")


def test_parse_history_and_moves() -> None:
    text = (
        ":GameBot(TD):\n:<gb> QueryResult\n"
        ":<gb> 740237783:jkalle:MiCuenta:1348:1351:1-0:blitz:1:5:5:Res:B30:67:1773187273\n"
        ":<gb> 721236792:MiCuenta:Feryal:1409:1260:1-0:wild/fr:0:5:5:Res:A00:0:1763767203\n"
        "fics% \nalgo suelto\n"
    )
    first, second = parse_history(text)
    assert (first.game_id, first.white, first.black, first.white_elo, first.plies, first.rated) == (
        "740237783", "jkalle", "MiCuenta", 1348, 67, True,
    )  # fmt: skip
    assert (second.kind, second.rated, second.plies, second.base_min, second.inc_s) == ("wild/fr", False, 0, 5, 5)
    moves = "Move  a  b\n----  -  -\n  1.  e4      (0:00)     c5      (0:00)  \n  2.  Nf3     (0:00)  \n      {Black resigns} 1-0\n"
    assert parse_moves(moves) == ["e4", "c5", "Nf3"]


def test_gamebot_pgn_matches_web_header() -> None:
    g = FicsGame.from_gamebot(gb_game(740237783, "Tue Mar 10, 12:52 PDT 2026", white="jkalle", black="MiCuenta"))
    web = FicsGame.parse(fics_game(740237783, "2026.03.10 15:52:00", white="jkalle", black="MiCuenta"))
    for tag in ("Event", "White", "Black", "WhiteElo", "BlackElo", "TimeControl", "Date", "Time", "Result", "PlyCount"):
        assert g.tags[tag] == web.tags[tag], tag
    assert g.pgn.endswith("1. e4 e5 2. Nf3 Nc6 {Black resigns} 1-0")
    rec = g.to_record(ME)
    assert rec.played_at_utc == "2026-03-10T19:52:00Z" and rec.raw["via"] == "gamebot"
    assert rec.raw["move_times_s"] is None


# ---- cliente telnet ------------------------------------------------------------------ #


def _collect(server: FakeGameBotServer, known: set[str], max_games: int = 100) -> tuple[int, list[str], int]:
    got: list[str] = []
    pauses = []
    n = client.gamebot_new(
        "MiCuenta", known.__contains__, lambda g: got.append(g.entry.game_id),
        pause=lambda: pauses.append(1), max_games=max_games, connect=lambda: server,
    )  # fmt: skip
    return n, got, len(pauses)


def test_gamebot_pages_until_first_known() -> None:
    games = [(105 - i, "MiCuenta", "Rival", MOVES) for i in range(5)]  # 105 … 101
    server = FakeGameBotServer(games, page=2)
    n, got, pauses = _collect(server, known={"102"})
    assert (n, got, pauses) == (3, ["105", "104", "103"], 2)
    commands = [s.split(" ", 1)[1] for s in server.sent if s[:1].isdigit()]
    assert commands == [
        "tell GameBot history MiCuenta -bot",
        "tell GameBot examine 1", "forward 999", "moves", "unexamine",
        "tell GameBot examine 2", "forward 999", "moves", "unexamine",
        "tell GameBot next -bot",
        "tell GameBot examine 1", "forward 999", "moves", "unexamine",
    ]  # fmt: skip
    assert server.sent[-1] == "quit" and server.closed


def test_gamebot_limits_and_end_of_history() -> None:
    games = [(105 - i, "MiCuenta", "Rival", MOVES) for i in range(3)]
    assert _collect(FakeGameBotServer(games, page=2), known=set())[:2] == (3, ["105", "104", "103"])
    assert _collect(FakeGameBotServer(games, page=2), known=set(), max_games=1)[:2] == (1, ["105"])


def test_gamebot_checks() -> None:
    # Jugadores distintos de los del listado: no se guarda nada
    server = FakeGameBotServer([(105, "MiCuenta", "Rival", MOVES)])
    server.wrong_players = True
    with pytest.raises(GameBotError, match="se esperaba"):
        _collect(server, known=set())
    assert "unexamine" in [s.split(" ", 1)[-1] for s in server.sent]
    # Número de jugadas distinto del listado
    server = FakeGameBotServer([(105, "MiCuenta", "Rival", MOVES)])
    real_page = server._page

    def short_page() -> None:
        real_page()
        server.out = server.out.replace(b":Res:C44:5:", b":Res:C44:6:")

    server._page = short_page  # type: ignore[method-assign]
    with pytest.raises(GameBotError, match="5 medias jugadas, se esperaban 6"):
        _collect(server, known=set())
    # Aviso o bloqueo de GameBot
    with pytest.raises(GameBotError, match="You are being ignored"):
        _collect(FakeGameBotServer([], reply="You are being ignored for 10 minutes."), known=set())


# ---- respaldo en la sincronización ------------------------------------------------- #


def _web_down(source: FakeFics, year: int = 2026) -> None:
    source.errors[f"year:{year}"].extend(ServerError("HTTP 502") for _ in range(10))


def test_fallback_when_web_is_down_then_completed_by_web(data_dir: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    games = {2026: [fics_game(740237734, "2026.03.10 15:34:00", black="schachmuster")], 2025: [fics_game(721333542, "2025.12.21 08:04:00")]}
    source = FakeFics(games)
    run_fics(data_dir, source, now="2026-03-15T12:00:00Z")

    # Dos partidas nuevas; la web cae.
    source.gamebot = [
        gb_game(740300002, "Fri Mar 20, 11:00 PDT 2026"),
        gb_game(740300001, "Fri Mar 20, 10:40 PDT 2026", white="Rival", black="MiCuenta"),
        gb_game(740237734, "Tue Mar 10, 12:34 PDT 2026", black="schachmuster"),  # ya está: para aquí
    ]
    _web_down(source)
    result = run_fics(data_dir, source, now="2026-03-21T12:00:00Z")
    assert (result.exit_code, result.stopped_reason) == (EXIT_TEMPFAIL, "server_error")
    assert (result.via_gamebot, result.found) == (2, 2)
    rows = _rows(data_dir)
    gb = rows["740300001"]
    assert json.loads(gb["raw_json"])["via"] == "gamebot" and json.loads(gb["raw_json"])["move_times_s"] is None
    assert (gb["played_at_utc"], gb["my_color"], gb["my_result"]) == ("2026-03-20T17:40:00Z", "black", "loss")
    mar = data_dir / f"chess/fics/{ME}/2026/03.pgn"
    ids = [chess.pgn_tags(c)["FICSGamesDBGameNo"] for c in chess.split_pgn(mar.read_text())]
    assert ids == ["740237734", "740300001", "740300002"]
    assert "GameBot: 2 partidas nuevas" in caplog.text

    # La web vuelve con esas partidas: se sustituyen (BD y fichero), sin duplicar.
    source.errors.clear()
    games[2026] += [
        fics_game(740300001, "2026.03.20 13:40:00", white="Rival", black="MiCuenta"),
        fics_game(740300002, "2026.03.20 14:00:00"),
    ]
    result = run_fics(data_dir, source, now="2026-03-22T12:00:00Z")
    assert (result.exit_code, result.completed, result.found) == (EXIT_OK, 2, 0)
    rows = _rows(data_dir)
    assert len(rows) == 4
    raw = json.loads(rows["740300001"]["raw_json"])
    assert raw["via"] == "web" and raw["move_times_s"] == [0, 0, 7, 65]
    text = mar.read_text()
    assert text.count("[Event ") == 3 and text.count("%emt") == 12
    assert "completadas con los tiempos de la web" in caplog.text
    assert "2026: 3 partidas, +0 nuevas" in caplog.text  # B-007: las completadas no son nuevas


def test_no_fallback_without_games_or_in_dry_run(data_dir: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    source = FakeFics({2026: [fics_game(1, "2026.03.10 15:34:00")]})
    source.gamebot = [gb_game(2, "Fri Mar 20, 11:00 PDT 2026")]
    _web_down(source)
    result = run_fics(data_dir, source, now="2026-03-21T12:00:00Z")
    assert result.exit_code == EXIT_TEMPFAIL and ("gamebot", "MiCuenta") not in source.calls
    assert "la BD no tiene partidas" in caplog.text

    source.errors.clear()
    run_fics(data_dir, source, now="2026-03-21T13:00:00Z")
    _web_down(source)
    result = run_fics(data_dir, source, now="2026-03-23T12:00:00Z", dry_run=True)
    assert result.exit_code == EXIT_TEMPFAIL and ("gamebot", "MiCuenta") not in source.calls


def test_fallback_cut_keeps_what_arrived(data_dir: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    source = FakeFics({2026: [fics_game(1, "2026.03.10 15:34:00")]})
    run_fics(data_dir, source, now="2026-03-15T12:00:00Z")
    source.gamebot = [gb_game(3, "Fri Mar 20, 11:00 PDT 2026"), gb_game(2, "Fri Mar 20, 10:00 PDT 2026")]
    source.gamebot_fail_after = 1
    _web_down(source)
    result = run_fics(data_dir, source, now="2026-03-21T12:00:00Z")
    assert result.exit_code == EXIT_TEMPFAIL and result.via_gamebot == 1
    assert set(_rows(data_dir)) == {"1", "3"}
    assert "El respaldo por GameBot se ha cortado" in caplog.text


def test_rate_limit_does_not_trigger_fallback(data_dir: Path) -> None:
    from trail_harvest.collectors.fics.client import RateLimitedError

    source = FakeFics({2026: [fics_game(1, "2026.03.10 15:34:00")]})
    run_fics(data_dir, source, now="2026-03-15T12:00:00Z")
    source.gamebot = [gb_game(2, "Fri Mar 20, 11:00 PDT 2026")]
    source.errors["year:2026"].extend(RateLimitedError("429", retry_after=60) for _ in range(10))
    result = run_fics(data_dir, source, now="2026-03-21T12:00:00Z")
    assert result.stopped_reason == "rate_limited" and ("gamebot", "MiCuenta") not in source.calls
