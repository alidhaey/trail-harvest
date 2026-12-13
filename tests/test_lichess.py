"""Lichess (F-010): sync por tandas, cursor con partidas en curso, conversión,
recuento, errores, token y cliente HTTP. Sin red."""

from __future__ import annotations

import io
import json
import logging
import sqlite3
import stat
from pathlib import Path
from typing import Any

import pytest
import requests

from trail_harvest.collectors.lichess import cli, client
from trail_harvest.collectors.lichess.client import (
    AuthRequiredError,
    LichessApiSource,
    RateLimitedError,
    ServerError,
    UserNotFoundError,
)
from trail_harvest.collectors.lichess.models import LichessGame
from trail_harvest.collectors.lichess.sync import (
    EXIT_AUTH,
    EXIT_ITEMS_FAILED,
    EXIT_OK,
    EXIT_TEMPFAIL,
    cursor_key,
)
from trail_harvest.common import db
from trail_harvest.common.logging_setup import redact

from .lichess_fakes import ME, FakeLichess, game, ms, run_lichess


def _rows(data_dir: Path, sql: str = "SELECT * FROM chess_games ORDER BY played_at_utc") -> list[sqlite3.Row]:
    conn = db.connect(db.db_path(data_dir), readonly=True)
    rows = list(conn.execute(sql))
    conn.close()
    return rows


def _cursor(data_dir: Path) -> int | None:
    conn = db.connect(db.db_path(data_dir), readonly=True)
    value = db.get_state(conn, "lichess", cursor_key(ME))
    conn.close()
    return None if value is None else int(value)


def three_games() -> list[dict[str, Any]]:
    return [
        game("g1", "2026-02-27T20:00:00Z"),
        game("g2", "2026-03-01T10:00:00Z", white="rival", black=ME, winner="white"),
        game("g3", "2026-03-05T21:30:00Z", winner=None, status="draw"),
    ]


# ---- sincronización ---------------------------------------------------------- #


def test_first_sync_stores_games_and_raw_files(data_dir: Path) -> None:
    source = FakeLichess(three_games())

    result = run_lichess(data_dir, source)

    assert result.exit_code == EXIT_OK
    assert (result.found, result.received, result.ongoing) == (3, 3, 0)
    rows = _rows(data_dir)
    assert [r["game_id"] for r in rows] == ["g1", "g2", "g3"]
    g1, g2, g3 = rows
    assert (g1["account"], g1["white"], g1["black"], g1["my_color"]) == (ME, ME, "rival", "white")
    assert (g1["result"], g1["my_result"], g2["my_result"], g3["my_result"]) == ("1-0", "win", "loss", "draw")
    assert (g1["speed"], g1["time_control"], g1["rated"], g1["variant"]) == ("blitz", "300+3", 1, "standard")
    assert (g1["eco"], g1["opening"], g1["my_rating"], g1["opp_rating"]) == ("C20", "King's Pawn Game", 1650, 1620)
    assert (g2["my_rating"], g2["opp_rating"]) == (1620, 1650)
    assert g1["url"] == "https://lichess.org/g1"
    assert g1["played_at_utc"] == "2026-02-27T20:00:00Z"
    assert g1["pgn"].startswith('[Event "Rated blitz game"]')
    assert json.loads(g1["raw_json"])["id"] == "g1"

    # Un NDJSON por mes UTC, con la línea tal cual llegó.
    feb = data_dir / "chess/lichess/micuenta/2026/02.ndjson"
    mar = data_dir / "chess/lichess/micuenta/2026/03.ndjson"
    assert g1["raw_path"] == "chess/lichess/micuenta/2026/02.ndjson"
    assert [json.loads(x)["id"] for x in feb.read_bytes().splitlines()] == ["g1"]
    assert [json.loads(x)["id"] for x in mar.read_bytes().splitlines()] == ["g2", "g3"]

    assert _cursor(data_dir) == ms("2026-03-05T21:30:00Z") + 1
    run = _rows(data_dir, "SELECT * FROM sync_runs")[-1]
    assert (run["source"], run["found"], run["exit_code"]) == ("lichess", 3, 0)
    assert source.exports()[0][2] is None  # primera vez: desde el principio


def test_next_sync_only_asks_from_cursor_and_appends(data_dir: Path) -> None:
    source = FakeLichess(three_games())
    run_lichess(data_dir, source)
    mar = data_dir / "chess/lichess/micuenta/2026/03.ndjson"
    before = mar.stat().st_mtime_ns

    again = run_lichess(data_dir, source)
    assert (again.found, again.received) == (0, 0)
    assert source.exports()[-1][2] == ms("2026-03-05T21:30:00Z") + 1
    assert mar.stat().st_mtime_ns == before  # nada nuevo: no se reescribe

    source.games.append(game("g4", "2026-03-20T18:00:00Z"))
    assert run_lichess(data_dir, source).found == 1
    assert [json.loads(x)["id"] for x in mar.read_bytes().splitlines()] == ["g2", "g3", "g4"]


def test_batches_and_resume_after_cut(data_dir: Path) -> None:
    games = [game(f"g{i}", f"2026-01-{i + 10:02d}T12:00:00Z") for i in range(5)]
    source = FakeLichess(games)
    original = source.export_games
    down = {"on": True}

    def flaky(username: str, since: int | None, max_games: int) -> list[bytes]:
        if down["on"] and since is not None:  # la 2.ª tanda no llega nunca
            raise ServerError("HTTP 503")
        return original(username, since, max_games)

    source.export_games = flaky  # type: ignore[method-assign]
    result = run_lichess(data_dir, source, batch_size=2)
    assert (result.exit_code, result.stopped_reason) == (EXIT_TEMPFAIL, "server_error")
    # La 1.ª tanda queda guardada, con su cursor.
    assert [r["game_id"] for r in _rows(data_dir)] == ["g0", "g1"]
    assert _cursor(data_dir) == games[1]["createdAt"] + 1

    down["on"] = False
    source.calls.clear()
    result = run_lichess(data_dir, source, batch_size=2)
    assert (result.exit_code, result.found) == (EXIT_OK, 3)
    assert [r["game_id"] for r in _rows(data_dir)] == ["g0", "g1", "g2", "g3", "g4"]
    assert [c[2] for c in source.exports()] == [games[1]["createdAt"] + 1, games[3]["createdAt"] + 1]


def test_ongoing_correspondence_game_pins_the_cursor(data_dir: Path) -> None:
    corr = game("corr", "2026-01-05T09:00:00Z", status="started", winner=None, speed="correspondence", clock=None, days=3)
    later = [game("b1", "2026-01-10T20:00:00Z"), game("b2", "2026-01-12T20:00:00Z")]
    source = FakeLichess([corr, *later])

    first = run_lichess(data_dir, source)
    assert (first.found, first.ongoing) == (2, 1)
    assert [r["game_id"] for r in _rows(data_dir)] == ["b1", "b2"]
    # El cursor se queda en el inicio de la partida en curso, no tras b2.
    assert _cursor(data_dir) == ms("2026-01-05T09:00:00Z")

    # Sigue en curso: se vuelve a pedir desde ahí; b1 y b2 se ignoran.
    second = run_lichess(data_dir, source)
    assert (second.found, second.received, second.ongoing) == (0, 3, 1)

    source.finish("corr", winner="black")
    third = run_lichess(data_dir, source)
    assert (third.found, third.ongoing) == (1, 0)
    row = {r["game_id"]: r for r in _rows(data_dir)}["corr"]
    assert (row["speed"], row["time_control"], row["result"], row["my_result"]) == ("correspondence", "1/259200", "0-1", "loss")
    assert row["raw_path"] == "chess/lichess/micuenta/2026/01.ndjson"
    assert _cursor(data_dir) == ms("2026-01-12T20:00:00Z") + 1


def test_limit_stops_and_next_run_continues(data_dir: Path) -> None:
    games = [game(f"g{i}", f"2026-04-0{i + 1}T12:00:00Z") for i in range(5)]
    source = FakeLichess(games)

    result = run_lichess(data_dir, source, limit=2)
    assert result.found == 2
    assert _cursor(data_dir) == games[1]["createdAt"] + 1

    result = run_lichess(data_dir, source)
    assert result.found == 3
    assert len(_rows(data_dir)) == 5


def test_full_rescans_without_duplicates(data_dir: Path) -> None:
    source = FakeLichess(three_games())
    run_lichess(data_dir, source)
    result = run_lichess(data_dir, source, full=True)
    assert (result.found, result.received) == (0, 3)
    assert source.exports()[-1][2] is None
    lines = (data_dir / "chess/lichess/micuenta/2026/03.ndjson").read_bytes().splitlines()
    assert len(lines) == 2


def test_dry_run_writes_nothing(data_dir: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    source = FakeLichess(three_games())
    result = run_lichess(data_dir, source, dry_run=True)
    assert (result.mode, result.found) == ("dry-run", 3)
    assert not data_dir.exists()
    assert "Partidas nuevas de MiCuenta en Lichess: 3" in caplog.text


def test_count_mismatch_warns(data_dir: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    result = run_lichess(data_dir, FakeLichess(three_games(), total=5))
    assert (result.platform_total, result.db_total) == (5, 3)
    assert "Lichess cuenta 5 partidas de MiCuenta; en la BD hay 3" in caplog.text

    caplog.clear()
    run_lichess(data_dir, FakeLichess(three_games()))
    assert "Recuento: Lichess 3 · BD 3" in caplog.text


def test_user_option_and_anonymous(data_dir: Path) -> None:
    source = FakeLichess(three_games(), token=False)
    result = run_lichess(data_dir, source, user="micuenta")
    assert result.exit_code == EXIT_OK
    assert ("user", "micuenta") in source.calls
    # La cuenta se guarda como la escribe Lichess, no como se tecleó.
    assert {r["account"] for r in _rows(data_dir)} == {ME}


def test_auth_rejected_and_rate_limit(data_dir: Path) -> None:
    source = FakeLichess(three_games())
    source.errors["account"].append(AuthRequiredError("HTTP 401"))
    assert run_lichess(data_dir, source).exit_code == EXIT_AUTH

    source = FakeLichess(three_games())
    source.errors["export"].extend(RateLimitedError("429", retry_after=60) for _ in range(5))
    result = run_lichess(data_dir, source)
    assert (result.exit_code, result.stopped_reason) == (EXIT_TEMPFAIL, "rate_limited")
    assert result.rate_limits == 1


def test_unreadable_line_counts_as_failed(data_dir: Path) -> None:
    source = FakeLichess(three_games())
    source.extra_lines = [b"{no es json"]
    result = run_lichess(data_dir, source)
    assert (result.exit_code, result.failed, result.found) == (EXIT_ITEMS_FAILED, 1, 3)


# ---- conversión ----------------------------------------------------------------- #


def _record(g: dict[str, Any]) -> db.ChessGameRecord:
    return LichessGame.parse(json.dumps(g).encode()).to_record(ME)


def test_record_without_pgn_ai_aborted_and_unlimited() -> None:
    draw = game("d", "2026-01-01T00:00:00Z", winner=None, status="stalemate", pgn=False)
    assert (_record(draw).result, _record(draw).my_result) == ("1/2-1/2", "draw")

    aborted = game("a", "2026-01-01T00:00:00Z", winner=None, status="aborted", pgn=False)
    assert (_record(aborted).result, _record(aborted).my_result) == ("*", None)

    ai = game("ai", "2026-01-01T00:00:00Z", clock=None)
    ai["players"]["black"] = {"aiLevel": 3}
    rec = _record(ai)
    assert (rec.black, rec.opp_rating, rec.time_control, rec.my_result) == ("Stockfish nivel 3", None, None, "win")

    other = _record(game("o", "2026-01-01T00:00:00Z", white="x", black="y"))
    assert (other.my_color, other.my_result, other.my_rating) == (None, None, None)


def test_parse_rejects_lines_without_id() -> None:
    with pytest.raises(ValueError):
        LichessGame.parse(b'{"createdAt": 1}')
    with pytest.raises(ValueError):
        LichessGame.parse(b"[]")


# ---- token y CLI ------------------------------------------------------------------ #


def test_find_token_precedence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert client.find_token() is None
    path = client.save_token("lip_fichero")
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert client.find_token() == "lip_fichero"
    monkeypatch.setenv(client.TOKEN_ENV_VAR, "lip_entorno")
    assert client.find_token() == "lip_entorno"
    assert client.find_token(path) == "lip_fichero"  # fichero explícito manda
    with pytest.raises(AuthRequiredError):
        client.find_token(tmp_path / "no-existe")
    monkeypatch.setenv(client.TOKEN_ENV_VAR, "  ")
    with pytest.raises(AuthRequiredError):
        client.find_token()


def test_token_command_validates_before_saving(monkeypatch: pytest.MonkeyPatch) -> None:
    accepted: list[str | None] = []

    def fake_account(self: LichessApiSource) -> dict[str, Any]:
        accepted.append(self._token)
        if self._token == "lip_malo":
            raise AuthRequiredError("HTTP 401")
        return {"username": ME}

    monkeypatch.setattr(LichessApiSource, "account", fake_account)
    monkeypatch.setattr("sys.stdin", io.StringIO("lip_malo\n"))
    assert cli.main(["token"]) == EXIT_AUTH
    assert client.find_token() is None

    monkeypatch.setattr("sys.stdin", io.StringIO("lip_bueno\n"))
    assert cli.main(["token"]) == EXIT_OK
    assert client.find_token() == "lip_bueno"
    assert accepted == ["lip_malo", "lip_bueno"]


def test_sync_without_token_needs_user(tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as e:
        cli.main(["sync", "--data-dir", str(tmp_path / "d"), "--dry-run"])
    assert e.value.code == 2


def test_cli_never_accepts_token_as_argument() -> None:
    parser = cli.build_parser()
    for name in ("token", "sync"):
        sub = parser._subparsers._group_actions[0].choices[name]  # type: ignore[union-attr]
        options = {s for a in sub._actions for s in a.option_strings}
        assert not any("token" in o and o != "--token-file" for o in options)
        assert "--token" not in options


def test_redacts_lichess_tokens() -> None:
    assert "abc123" not in redact("Authorization: Bearer lip_abc123")
    assert redact("token lip_aB-9_x rechazado") == "token lip_[REDACTED] rechazado"


# ---- cliente HTTP --------------------------------------------------------------- #


class FakeResponse:
    def __init__(self, status: int, body: bytes = b"") -> None:
        self.status_code = status
        self.content = body
        self.ok = 200 <= status < 300

    def json(self) -> Any:
        return json.loads(self.content)


class FakeSession:
    def __init__(self, *responses: FakeResponse) -> None:
        self.responses = list(responses)
        self.requests: list[dict[str, Any]] = []

    def get(self, url: str, *, headers: dict[str, str], params: dict[str, str] | None, timeout: float) -> FakeResponse:
        self.requests.append({"url": url, "headers": headers, "params": params})
        return self.responses.pop(0)


def test_client_export_params_and_headers() -> None:
    body = b'{"id":"a","createdAt":1}\n\n{"id":"b","createdAt":2}\n'
    session = FakeSession(FakeResponse(200, body))
    src = LichessApiSource("lip_x", session=session)  # type: ignore[arg-type]
    assert src.export_games(ME, 1_700_000_000_000, 300) == [b'{"id":"a","createdAt":1}', b'{"id":"b","createdAt":2}']
    req = session.requests[0]
    assert req["url"] == "https://lichess.org/api/games/user/MiCuenta"
    assert req["headers"] == {"Accept": "application/x-ndjson", "Authorization": "Bearer lip_x"}
    p = req["params"]
    assert (p["since"], p["max"], p["sort"], p["ongoing"], p["finished"], p["pgnInJson"]) == (
        "1700000000000", "300", "dateAsc", "true", "true", "true",
    )  # fmt: skip

    anon = FakeSession(FakeResponse(200, b""))
    LichessApiSource(None, session=anon).export_games(ME, None, 10)  # type: ignore[arg-type]
    assert "Authorization" not in anon.requests[0]["headers"]
    assert "since" not in anon.requests[0]["params"]


@pytest.mark.parametrize(
    ("status", "error"),
    [(429, RateLimitedError), (503, ServerError), (401, AuthRequiredError), (404, UserNotFoundError)],
)
def test_client_errors(status: int, error: type[Exception]) -> None:
    src = LichessApiSource("lip_x", session=FakeSession(FakeResponse(status)))  # type: ignore[arg-type]
    with pytest.raises(error) as e:
        src.export_games(ME, None, 1)
    assert "lip_x" not in str(e.value)
    if status == 429:
        assert e.value.retry_after == 60  # type: ignore[attr-defined]


def test_client_network_error_and_bad_username() -> None:
    class Broken:
        def get(self, *a: Any, **k: Any) -> Any:
            raise requests.exceptions.ChunkedEncodingError("cortado")

    with pytest.raises(ServerError):
        LichessApiSource(None, session=Broken()).user(ME)  # type: ignore[arg-type]
    with pytest.raises(client.SourceError):
        LichessApiSource(None, session=FakeSession()).user("../api/account")  # type: ignore[arg-type]
