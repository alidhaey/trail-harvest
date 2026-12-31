"""Chess.com (F-011): meses y cursor, cierre de mes, reescritura solo si
cambia, correspondencia, conversión, recuento, errores, usuario y cliente
HTTP. Sin red."""

from __future__ import annotations

import json
import logging
import sqlite3
import stat
from pathlib import Path
from typing import Any

import pytest

from trail_harvest.collectors.chesscom import cli, client
from trail_harvest.collectors.chesscom.client import (
    ChesscomApiSource,
    RateLimitedError,
    ServerError,
    SourceError,
    UserNotFoundError,
)
from trail_harvest.collectors.chesscom.models import ChesscomGame, game_id_from_url
from trail_harvest.collectors.chesscom.sync import (
    EXIT_AUTH,
    EXIT_ITEMS_FAILED,
    EXIT_OK,
    EXIT_TEMPFAIL,
    cursor_key,
    month_settled,
    next_month,
)
from trail_harvest.common import db

from .chesscom_fakes import ME, FakeChesscom, cc_game, run_chesscom


def _rows(data_dir: Path) -> dict[str, sqlite3.Row]:
    conn = db.connect(db.db_path(data_dir), readonly=True)
    rows = {r["game_id"]: r for r in conn.execute("SELECT * FROM chess_games WHERE source = 'chesscom'")}
    conn.close()
    return rows


def _cursor(data_dir: Path) -> str | None:
    conn = db.connect(db.db_path(data_dir), readonly=True)
    value = db.get_state(conn, "chesscom", cursor_key(ME))
    conn.close()
    return value


def _file(data_dir: Path, month: str) -> Path:
    return data_dir / f"chess/chesscom/{ME}/{month}.json"


def games_feb_mar() -> list[dict[str, Any]]:
    return [
        cc_game(101, "2026-02-10T20:10:00Z"),
        cc_game(102, "2026-02-11T21:00:00Z", white="Rival", black="MiCuenta"),  # gana blancas: pierdo
        cc_game(103, "2026-03-02T19:30:00Z", white_result="agreed", black_result="agreed", time_class="rapid", time_control="600"),
    ]


# ---- meses, cursor y ficheros ---------------------------------------------------- #


def test_month_helpers() -> None:
    assert next_month("2026/03") == "2026/04"
    assert next_month("2026/12") == "2027/01"
    from datetime import UTC, datetime

    assert not month_settled("2026/03", datetime(2026, 4, 2, 23, 59, tzinfo=UTC), 2)
    assert month_settled("2026/03", datetime(2026, 4, 3, tzinfo=UTC), 2)


def test_first_sync_stores_months_and_pins_open_month(data_dir: Path) -> None:
    source = FakeChesscom(games_feb_mar())

    result = run_chesscom(data_dir, source, now="2026-03-15T12:00:00Z")

    assert result.exit_code == EXIT_OK
    assert (result.found, result.months, result.files_written) == (3, 2, 2)
    rows = _rows(data_dir)
    assert set(rows) == {"live/101", "live/102", "live/103"}
    r1, r2, r3 = rows["live/101"], rows["live/102"], rows["live/103"]
    assert (r1["account"], r1["white"], r1["black"], r1["my_color"]) == (ME, "MiCuenta", "Rival", "white")
    assert (r1["result"], r1["my_result"], r2["my_result"], r3["my_result"]) == ("1-0", "win", "loss", "draw")
    assert (r1["speed"], r1["time_control"], r1["rated"], r1["variant"]) == ("blitz", "180+2", 1, "standard")
    assert (r3["speed"], r3["time_control"]) == ("rapid", "600")
    assert (r1["eco"], r1["opening"]) == ("C20", "Kings Pawn Opening")
    assert (r1["my_rating"], r1["opp_rating"], r2["my_rating"], r2["opp_rating"]) == (1500, 1450, 1450, 1500)
    assert r1["url"] == "https://www.chess.com/game/live/101"
    assert r1["played_at_utc"] == "2026-02-10T20:02:00Z"  # inicio, del PGN (UTCDate/UTCTime)
    assert r1["raw_path"] == f"chess/chesscom/{ME}/2026/02.json"

    # Respuesta del mes tal cual.
    feb = json.loads(_file(data_dir, "2026/02").read_bytes())
    assert [g["url"][-3:] for g in feb["games"]] == ["101", "102"]
    # Febrero está cerrado (pasaron 2 días); marzo, no: el cursor se queda en marzo.
    assert _cursor(data_dir) == "2026/03"


def test_rewrites_only_when_month_changes(data_dir: Path) -> None:
    source = FakeChesscom(games_feb_mar())
    run_chesscom(data_dir, source, now="2026-03-15T12:00:00Z")
    mar = _file(data_dir, "2026/03")
    before = mar.stat().st_mtime_ns

    again = run_chesscom(data_dir, source, now="2026-03-16T12:00:00Z")
    assert source.months_asked()[-1:] == ["2026/03"] and "2026/02" not in source.months_asked()[2:]
    assert (again.found, again.files_written) == (0, 0)
    assert mar.stat().st_mtime_ns == before

    source.games.append(cc_game(104, "2026-03-16T20:00:00Z"))
    third = run_chesscom(data_dir, source, now="2026-03-17T12:00:00Z")
    assert (third.found, third.files_written) == (1, 1)
    assert len(json.loads(mar.read_bytes())["games"]) == 2


def test_month_change_asks_previous_until_settled(data_dir: Path) -> None:
    source = FakeChesscom(games_feb_mar())
    run_chesscom(data_dir, source, now="2026-03-15T12:00:00Z")

    # Partida del 31 de marzo que Chess.com publica con retraso.
    late = cc_game(105, "2026-03-31T23:50:00Z")
    source.calls.clear()
    run_chesscom(data_dir, source, now="2026-04-01T08:00:00Z")
    assert source.months_asked() == ["2026/03"]
    assert _cursor(data_dir) == "2026/03"  # aún no han pasado 2 días

    source.games.append(late)
    source.calls.clear()
    result = run_chesscom(data_dir, source, now="2026-04-02T08:00:00Z")
    assert result.found == 1 and "live/105" in _rows(data_dir)
    assert _cursor(data_dir) == "2026/03"

    source.calls.clear()
    run_chesscom(data_dir, source, now="2026-04-03T08:00:00Z")
    assert source.months_asked() == ["2026/03"]
    assert _cursor(data_dir) == "2026/04"  # marzo, cerrado: no se vuelve a pedir

    source.calls.clear()
    run_chesscom(data_dir, source, now="2026-04-04T08:00:00Z")
    assert source.months_asked() == []


def test_daily_game_filed_in_end_month_with_start_time(data_dir: Path) -> None:
    corr = cc_game(
        777, "2026-05-20T10:00:00Z", start="2026-02-03T09:00:00Z", daily=True,
        time_class="daily", time_control="1/259200", white="Rival", black="MiCuenta",
        white_result="resigned", black_result="win",
    )  # fmt: skip
    source = FakeChesscom([*games_feb_mar(), corr])
    run_chesscom(data_dir, source, now="2026-05-25T12:00:00Z")
    row = _rows(data_dir)["daily/777"]
    assert (row["speed"], row["time_control"], row["my_result"]) == ("correspondence", "1/259200", "win")
    assert row["played_at_utc"] == "2026-02-03T09:00:00Z"
    assert row["raw_path"] == f"chess/chesscom/{ME}/2026/05.json"


def test_live_and_daily_ids_do_not_collide(data_dir: Path) -> None:
    source = FakeChesscom([cc_game(5, "2026-02-10T20:10:00Z"), cc_game(5, "2026-02-11T20:10:00Z", daily=True)])
    run_chesscom(data_dir, source, now="2026-03-15T12:00:00Z")
    assert set(_rows(data_dir)) == {"live/5", "daily/5"}


def test_full_rescans_all_months(data_dir: Path) -> None:
    source = FakeChesscom(games_feb_mar())
    run_chesscom(data_dir, source, now="2026-04-15T12:00:00Z")
    assert _cursor(data_dir) == "2026/04"
    source.calls.clear()
    result = run_chesscom(data_dir, source, now="2026-04-16T12:00:00Z", full=True)
    assert source.months_asked() == ["2026/02", "2026/03"]
    assert (result.found, result.files_written) == (0, 0)


def test_dry_run_writes_nothing(data_dir: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    result = run_chesscom(data_dir, FakeChesscom(games_feb_mar()), now="2026-03-15T12:00:00Z", dry_run=True)
    assert (result.mode, result.found) == ("dry-run", 3)
    assert not data_dir.exists()
    assert f"Partidas nuevas de {ME} en Chess.com: 3" in caplog.text


def test_count_check(data_dir: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    result = run_chesscom(data_dir, FakeChesscom(games_feb_mar(), stats_total=10), now="2026-03-15T12:00:00Z")
    assert (result.platform_rated, result.db_rated) == (10, 3)
    assert "Chess.com cuenta 10 partidas en sus estadísticas; en la BD hay 3 puntuables" in caplog.text

    caplog.clear()
    source = FakeChesscom(games_feb_mar())
    source.errors["stats"].append(SourceError("HTTP 400"))
    result = run_chesscom(data_dir, source, now="2026-03-16T12:00:00Z")
    assert result.exit_code == EXIT_OK and result.platform_rated is None
    assert "No se ha podido comprobar el recuento" in caplog.text


def test_unknown_user_and_rate_limit(data_dir: Path) -> None:
    source = FakeChesscom(games_feb_mar())
    source.exists = False
    assert run_chesscom(data_dir, source, now="2026-03-15T12:00:00Z").exit_code == EXIT_AUTH

    source = FakeChesscom(games_feb_mar())
    source.errors["month:2026/03"].extend(RateLimitedError("429", retry_after=60) for _ in range(5))
    result = run_chesscom(data_dir, source, now="2026-04-15T12:00:00Z")
    assert (result.exit_code, result.stopped_reason) == (EXIT_TEMPFAIL, "rate_limited")
    # Febrero quedó guardado y el cursor apunta a marzo, el que falló.
    assert set(_rows(data_dir)) == {"live/101", "live/102"}
    assert _cursor(data_dir) == "2026/03"


def test_unreadable_month_pins_cursor(data_dir: Path) -> None:
    source = FakeChesscom(games_feb_mar())
    source.broken_months.add("2026/02")
    result = run_chesscom(data_dir, source, now="2026-04-15T12:00:00Z")
    assert (result.exit_code, result.failed) == (EXIT_ITEMS_FAILED, 1)
    assert set(_rows(data_dir)) == {"live/103"}
    assert _cursor(data_dir) == "2026/02"  # se reintentará
    assert not _file(data_dir, "2026/02").exists()

    source.broken_months.clear()
    run_chesscom(data_dir, source, now="2026-04-16T12:00:00Z")
    assert set(_rows(data_dir)) == {"live/101", "live/102", "live/103"}
    assert _cursor(data_dir) == "2026/04"


@pytest.mark.parametrize("dry_run", [False, True])
@pytest.mark.parametrize("broken", [True, False])
def test_bad_response_keeps_the_good_month_file(
    data_dir: Path, caplog: pytest.LogCaptureFixture, broken: bool, dry_run: bool
) -> None:
    """B-017: ni una respuesta ilegible ni una vacía sustituyen al fichero."""
    source = FakeChesscom(games_feb_mar())
    run_chesscom(data_dir, source, now="2026-03-15T12:00:00Z")
    good = _file(data_dir, "2026/03").read_bytes()

    if broken:
        source.broken_months.add("2026/03")
    else:
        source.month = lambda username, month: b'{"games":[]}'  # type: ignore[method-assign]
    result = run_chesscom(data_dir, source, now="2026-04-15T12:00:00Z", dry_run=dry_run)

    assert result.failed == 1
    if not dry_run:
        assert (result.exit_code, result.files_written) == (EXIT_ITEMS_FAILED, 0)
    assert _file(data_dir, "2026/03").read_bytes() == good
    assert _cursor(data_dir) == "2026/03"  # se reintentará
    assert broken or "faltan 1 partidas" in caplog.text


def test_incomplete_response_still_adds_new_games(data_dir: Path) -> None:
    source = FakeChesscom(games_feb_mar())
    run_chesscom(data_dir, source, now="2026-03-15T12:00:00Z")
    month = _file(data_dir, "2026/03")
    good, lost = month.read_bytes(), source.games.pop()

    source.games.append(cc_game(104, "2026-03-16T20:00:00Z"))
    result = run_chesscom(data_dir, source, now="2026-03-17T12:00:00Z")
    assert (result.exit_code, result.found) == (EXIT_ITEMS_FAILED, 1)
    assert month.read_bytes() == good
    assert "live/104" in _rows(data_dir)

    source.games.append(lost)  # la respuesta vuelve a estar completa
    result = run_chesscom(data_dir, source, now="2026-03-18T12:00:00Z")
    assert (result.exit_code, result.files_written) == (EXIT_OK, 1)
    assert len(json.loads(month.read_bytes())["games"]) == 2


def test_unreadable_month_file_is_replaced_by_a_good_response(data_dir: Path) -> None:
    source = FakeChesscom(games_feb_mar())
    run_chesscom(data_dir, source, now="2026-03-15T12:00:00Z")
    _file(data_dir, "2026/03").write_bytes(b"<html>error</html>")
    result = run_chesscom(data_dir, source, now="2026-03-16T12:00:00Z")
    assert (result.exit_code, result.files_written) == (EXIT_OK, 1)
    assert len(json.loads(_file(data_dir, "2026/03").read_bytes())["games"]) == 1


# ---- conversión ------------------------------------------------------------------- #


def test_game_id_and_fallbacks() -> None:
    assert game_id_from_url("https://www.chess.com/game/live/123") == "live/123"
    assert game_id_from_url("https://www.chess.com/game/daily/9") == "daily/9"
    assert game_id_from_url("https://www.chess.com/game/42") == "live/42"
    assert game_id_from_url(None) is None
    with pytest.raises(ValueError):
        ChesscomGame.parse({"url": "https://example.com"}, "2026/01")

    g = cc_game(1, "2026-01-05T10:00:00Z", white_result="timevsinsufficient", black_result="timeout", rules="chess960")
    g["pgn"] = None  # sin PGN: resultado por white/black.result e inicio = fin
    rec = ChesscomGame.parse(g, "2026/01").to_record(ME)
    assert (rec.result, rec.my_result, rec.variant, rec.eco) == ("1/2-1/2", "draw", "chess960", None)
    assert rec.played_at_utc == "2026-01-05T10:00:00Z"

    other = ChesscomGame.parse(cc_game(2, "2026-01-05T10:00:00Z", white="x", black="y"), "2026/01").to_record(ME)
    assert (other.my_color, other.my_result, other.my_rating) == (None, None, None)


# ---- usuario y CLI ------------------------------------------------------------------ #


def test_find_user_precedence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert client.find_user() is None
    path = client.save_user("micuenta")
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert client.find_user() == "micuenta"
    monkeypatch.setenv(client.USER_ENV_VAR, "otra_cuenta")
    assert client.find_user() == "otra_cuenta"
    assert client.find_user(path) == "micuenta"
    monkeypatch.setenv(client.USER_ENV_VAR, "no vale!")
    with pytest.raises(SourceError):
        client.find_user()


def test_user_command_checks_before_saving(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_player(self: ChesscomApiSource, username: str) -> dict[str, Any]:
        if username == "noexiste":
            raise UserNotFoundError("HTTP 404")
        return {"username": username.lower()}

    monkeypatch.setattr(ChesscomApiSource, "player", fake_player)
    assert cli.main(["user", "noexiste"]) == EXIT_AUTH
    assert client.find_user() is None
    assert cli.main(["user", "MiCuenta"]) == EXIT_OK
    assert client.find_user() == "micuenta"  # como lo escribe Chess.com


def test_sync_without_user_is_usage_error(tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as e:
        cli.main(["sync", "--data-dir", str(tmp_path / "d"), "--dry-run"])
    assert e.value.code == 2


# ---- cliente HTTP --------------------------------------------------------------- #


class FakeResponse:
    def __init__(self, status: int, body: bytes = b"{}") -> None:
        self.status_code = status
        self.content = body
        self.ok = 200 <= status < 300


class FakeSession:
    def __init__(self, *responses: FakeResponse) -> None:
        self.responses = list(responses)
        self.urls: list[str] = []

    def get(self, url: str, *, headers: dict[str, str], timeout: float) -> FakeResponse:
        self.urls.append(url)
        return self.responses.pop(0)


def test_client_archives_and_month() -> None:
    body = json.dumps({"archives": [
        "https://api.chess.com/pub/player/micuenta/games/2026/03",
        "https://api.chess.com/pub/player/micuenta/games/2025/11",
        "https://example.com/otra-cosa",
    ]}).encode()  # fmt: skip
    session = FakeSession(FakeResponse(200, body), FakeResponse(200, b'{"games": []}'))
    src = ChesscomApiSource(session=session)  # type: ignore[arg-type]
    assert src.archives("MiCuenta") == ["2025/11", "2026/03"]
    assert src.month("MiCuenta", "2026/03") == b'{"games": []}'
    assert session.urls == [
        "https://api.chess.com/pub/player/micuenta/games/archives",
        "https://api.chess.com/pub/player/micuenta/games/2026/03",
    ]
    with pytest.raises(SourceError):
        src.month("MiCuenta", "../../x")
    with pytest.raises(SourceError):
        src.player("../api")


@pytest.mark.parametrize(
    ("status", "error"),
    [(429, RateLimitedError), (503, ServerError), (404, UserNotFoundError), (410, UserNotFoundError), (400, SourceError)],
)
def test_client_errors(status: int, error: type[Exception]) -> None:
    src = ChesscomApiSource(session=FakeSession(FakeResponse(status)))  # type: ignore[arg-type]
    with pytest.raises(error):
        src.stats("micuenta")
