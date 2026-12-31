"""FICS (F-031): años y estado, parada por recuento de finger, ficheros PGN
por mes UTC, conversión (hora del servidor, ritmo, variante, tiempos por
jugada), errores, usuario, cliente web (cookie de visitante, zip, 404) y
telnet (block mode). Sin red."""

from __future__ import annotations

import io
import logging
import sqlite3
import stat
import zipfile
from pathlib import Path
from typing import Any

import pytest
import requests

from trail_harvest.collectors.fics import cli, client
from trail_harvest.collectors.fics.client import (
    FicsTelnet,
    FicsWebClient,
    RateLimitedError,
    ServerError,
    SourceError,
    UserNotFoundError,
    parse_finger,
)
from trail_harvest.collectors.fics.models import (
    FicsGame,
    move_times,
    server_time_to_utc,
    speed_from_time_control,
)
from trail_harvest.collectors.fics.sync import (
    EXIT_AUTH,
    EXIT_ITEMS_FAILED,
    EXIT_OK,
    EXIT_TEMPFAIL,
    done_key,
    year_settled,
)
from trail_harvest.common import chess, db

from .fics_fakes import FINGER_ME, ME, FakeFics, FakeTelnetServer, fics_game, run_fics


def _rows(data_dir: Path) -> dict[str, sqlite3.Row]:
    conn = db.connect(db.db_path(data_dir), readonly=True)
    rows = {r["game_id"]: r for r in conn.execute("SELECT * FROM chess_games WHERE source = 'fics'")}
    conn.close()
    return rows


def _state(data_dir: Path, key: str) -> str | None:
    conn = db.connect(db.db_path(data_dir), readonly=True)
    value = db.get_state(conn, "fics", key)
    conn.close()
    return value


def _file(data_dir: Path, month: str) -> Path:
    return data_dir / f"chess/fics/{ME}/{month}.pgn"


def history() -> dict[int, list[str]]:
    return {
        2026: [
            fics_game(740237734, "2026.03.10 15:34:00", black="schachmuster"),
            fics_game(740237783, "2026.03.10 15:52:00", white="jkalle", black="MiCuenta", result="1-0"),
        ],
        # 22:00 hora del Este del 31/12 = 03:00 UTC del 1/1: va a 2026/01.pgn
        2025: [fics_game(721333542, "2025.12.31 22:00:00", result="1/2-1/2")],
        2015: [
            fics_game(372238183, "2015.02.19 10:00:00", result="0-1"),
            fics_game(372279136, "2015.02.19 10:20:00", event="FICS unrated blitz game"),
        ],
    }


# ---- utilidades ---------------------------------------------------------------- #


def test_server_time_to_utc() -> None:
    # Hora del Este desde 2014-12-05 (EDT en verano, EST en invierno)
    assert server_time_to_utc("2026.03.10", "15:34:00") == "2026-03-10T19:34:00Z"
    assert server_time_to_utc("2025.12.21", "08:00:00") == "2025-12-21T13:00:00Z"
    assert server_time_to_utc("2014.12.05", "00:30:00") == "2014-12-05T05:30:00Z"
    # Antes, del Pacífico
    assert server_time_to_utc("2014.06.01", "12:00:00") == "2014-06-01T19:00:00Z"
    assert server_time_to_utc("2014.12.04", "12:00:00") == "2014-12-04T20:00:00Z"
    assert server_time_to_utc("2014.13.40", "12:00:00") is None
    assert server_time_to_utc(None, "12:00:00") is None


def test_speed_and_move_times() -> None:
    assert speed_from_time_control("300+5") == "blitz"
    assert speed_from_time_control("120+0") == "lightning"
    assert speed_from_time_control("900+0") == "standard"
    assert speed_from_time_control("0+0") == "untimed"
    assert speed_from_time_control("?") is None
    pgn = '[Event "x"]\n\n1. e4 {[%emt 00:00:00]} e5 {[%emt 00:01:07]} 2. Nf3 {[%emt 1.159]} *'
    assert move_times(pgn) == [0, 67, 1.159]


def test_year_settled() -> None:
    from datetime import UTC, datetime

    assert not year_settled(2025, datetime(2026, 1, 2, 23, 59, tzinfo=UTC), 2)
    assert year_settled(2025, datetime(2026, 1, 3, tzinfo=UTC), 2)


def test_merge_pgn_replaces_sorts_and_skips_unchanged(tmp_path: Path) -> None:
    path = tmp_path / "m.pgn"
    a, b = fics_game(1, "2026.03.10 15:34:00"), fics_game(2, "2026.03.10 10:00:00")
    assert chess.merge_pgn(path, {"1": a}, "FICSGamesDBGameNo")
    assert chess.merge_pgn(path, {"2": b}, "FICSGamesDBGameNo")
    assert [chess.pgn_tags(c)["FICSGamesDBGameNo"] for c in chess.split_pgn(path.read_text())] == ["2", "1"]
    before = path.stat().st_mtime_ns
    assert not chess.merge_pgn(path, {"1": a, "2": b}, "FICSGamesDBGameNo")
    assert path.stat().st_mtime_ns == before
    a2 = a.replace("00:00:07", "00:00:09")
    assert chess.merge_pgn(path, {"1": a2}, "FICSGamesDBGameNo")
    chunks = {chess.pgn_tags(c)["FICSGamesDBGameNo"]: c for c in chess.split_pgn(path.read_text())}
    assert set(chunks) == {"1", "2"}
    assert "00:00:09" in chunks["1"] and "00:00:07" not in chunks["1"]


# ---- sincronización ------------------------------------------------------------ #


def test_first_sync_walks_back_until_finger_count(data_dir: Path) -> None:
    source = FakeFics(history())

    result = run_fics(data_dir, source, now="2026-03-15T12:00:00Z")

    assert result.exit_code == EXIT_OK
    # Del año actual hacia atrás; para en 2014 porque la BD ya tiene las 4 puntuables.
    assert source.years_asked() == list(range(2026, 2014, -1))
    assert source.fingers() == 1
    assert (result.found, result.received) == (5, 5)
    assert (result.platform_rated, result.db_rated) == (4, 4)

    rows = _rows(data_dir)
    assert set(rows) == {"740237734", "740237783", "721333542", "372238183", "372279136"}
    r = rows["740237734"]
    assert (r["account"], r["white"], r["black"], r["my_color"], r["result"], r["my_result"]) == (
        ME, "MiCuenta", "schachmuster", "white", "1-0", "win",
    )  # fmt: skip
    assert (r["speed"], r["time_control"], r["rated"], r["variant"], r["eco"]) == ("blitz", "300+5", 1, "standard", "C44")
    assert (r["my_rating"], r["opp_rating"], r["url"], r["opening"]) == (1500, 1450, None, None)
    assert r["played_at_utc"] == "2026-03-10T19:34:00Z"
    assert r["raw_path"] == f"chess/fics/{ME}/2026/03.pgn"
    assert "\r" not in r["pgn"] and "{[%emt 00:01:05]}" in r["pgn"]
    assert rows["740237783"]["my_result"] == "loss" and rows["740237783"]["my_rating"] == 1450
    assert rows["372279136"]["rated"] == 0
    assert rows["721333542"]["raw_path"] == f"chess/fics/{ME}/2026/01.pgn"

    mar = _file(data_dir, "2026/03").read_text()
    assert "\r" not in mar
    assert mar.index("740237734") < mar.index("740237783")  # por hora de inicio
    assert _file(data_dir, "2026/01.pgn".removesuffix(".pgn")).is_file()
    assert _file(data_dir, "2015/02").is_file()
    # Años cerrados: hechos; el actual, con la hora de la petición.
    assert _state(data_dir, done_key(ME)) == ",".join(str(y) for y in range(2015, 2026))
    assert _state(data_dir, f"year_fetched_at:{ME}:2026") == "2026-03-15T12:00:00Z"
    assert _state(data_dir, f"oldest:{ME}") == "2015"


def test_later_syncs_only_ask_current_year_and_respect_min_hours(data_dir: Path) -> None:
    source = FakeFics(history())
    run_fics(data_dir, source, now="2026-03-15T12:00:00Z")
    mar = _file(data_dir, "2026/03")
    before = mar.stat().st_mtime_ns

    source.calls.clear()
    soon = run_fics(data_dir, source, now="2026-03-15T20:00:00Z")
    assert (soon.exit_code, source.calls) == (EXIT_OK, [])  # < 12 h: ni web ni finger

    source.calls.clear()
    later = run_fics(data_dir, source, now="2026-03-16T01:00:00Z")
    assert source.years_asked() == [2026] and source.fingers() == 1
    assert (later.found, later.files_written) == (0, 0)
    assert mar.stat().st_mtime_ns == before

    source.games[2026].append(fics_game(750000000, "2026.03.20 18:00:00"))
    third = run_fics(data_dir, source, now="2026-03-21T12:00:00Z")
    assert (third.found, third.files_written) == (1, 1)
    assert _file(data_dir, "2026/03").read_text().count("[Event ") == 3


def test_new_year_asks_previous_until_settled(data_dir: Path) -> None:
    source = FakeFics(history())
    run_fics(data_dir, source, now="2026-12-31T12:00:00Z")
    source.calls.clear()
    run_fics(data_dir, source, now="2027-01-02T23:00:00Z")
    assert source.years_asked() == [2027, 2026]  # 2026 aún no está cerrado
    source.calls.clear()
    run_fics(data_dir, source, now="2027-01-03T06:00:00Z")
    assert source.years_asked() == [2026]  # 2027 se pidió hace < 12 h; 2026 ya está cerrado
    assert "2026" in (_state(data_dir, done_key(ME)) or "")
    source.calls.clear()
    run_fics(data_dir, source, now="2027-01-04T12:00:00Z")
    assert source.years_asked() == [2027]


def test_without_finger_walks_to_first_year_once(data_dir: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    source = FakeFics(history())
    source.errors["finger"].append(ServerError("sin conexión"))
    result = run_fics(data_dir, source, now="2026-03-15T12:00:00Z")
    assert result.exit_code == EXIT_OK and result.platform_rated is None
    assert source.years_asked() == list(range(2026, 2009, -1))
    assert "No se ha podido consultar finger" in caplog.text

    assert _state(data_dir, f"oldest:{ME}") == "2010"

    source.calls.clear()
    run_fics(data_dir, source, now="2026-03-16T12:00:00Z")
    assert source.years_asked() == [2026]


def test_full_asks_every_year(data_dir: Path) -> None:
    source = FakeFics(history())
    run_fics(data_dir, source, now="2026-03-15T12:00:00Z")
    source.calls.clear()
    result = run_fics(data_dir, source, now="2026-03-15T13:00:00Z", full=True)
    assert source.years_asked() == list(range(2026, 2009, -1))
    assert (result.found, result.files_written) == (0, 0)


def test_dry_run_writes_nothing(data_dir: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    source = FakeFics(history())
    result = run_fics(data_dir, source, now="2026-03-15T12:00:00Z", dry_run=True)
    assert (result.mode, result.found) == ("dry-run", 5)
    assert source.years_asked() == list(range(2026, 2014, -1))  # el recuento usa lo que se guardaría
    assert not data_dir.exists()
    assert f"Partidas nuevas de {ME} en FICS: 5" in caplog.text


def test_count_warning(data_dir: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    source = FakeFics(history(), rated={"blitz": 9, "bughouse": 50})
    result = run_fics(data_dir, source, now="2026-03-15T12:00:00Z")
    assert (result.platform_rated, result.db_rated) == (9, 4)  # sin bughouse
    assert "finger cuenta 9 puntuables" in caplog.text
    assert source.years_asked()[-1] == 2010  # no cuadra: hasta el primer año


def test_unknown_user_and_server_down(data_dir: Path) -> None:
    source = FakeFics(history())
    source.exists = False
    assert run_fics(data_dir, source, now="2026-03-15T12:00:00Z").exit_code == EXIT_AUTH

    source = FakeFics(history())
    source.errors["year:2025"].extend(ServerError("HTTP 503") for _ in range(10))
    result = run_fics(data_dir, source, now="2026-03-15T12:00:00Z")
    assert (result.exit_code, result.stopped_reason) == (EXIT_TEMPFAIL, "server_error")
    assert set(_rows(data_dir)) == {"740237734", "740237783"}  # 2026 quedó guardado
    assert _state(data_dir, done_key(ME)) is None

    source.calls.clear()
    source.errors.clear()
    run_fics(data_dir, source, now="2026-03-15T13:00:00Z")
    assert source.years_asked()[0] == 2025  # 2026 se pidió hace < 12 h; sigue por 2025
    assert len(_rows(data_dir)) == 5


def test_rate_limit_stops_with_tempfail(data_dir: Path) -> None:
    source = FakeFics(history())
    source.errors["year:2026"].extend(RateLimitedError("429", retry_after=60) for _ in range(10))
    result = run_fics(data_dir, source, now="2026-03-15T12:00:00Z")
    assert (result.exit_code, result.stopped_reason) == (EXIT_TEMPFAIL, "rate_limited")


def test_another_version_of_a_stored_game_is_not_mixed(data_dir: Path, caplog: pytest.LogCaptureFixture) -> None:
    """B-022: se conserva la guardada en la BD y en el fichero, y se avisa."""
    game = fics_game(1, "2026.03.10 15:34:00")
    source = FakeFics({2026: [game]})
    run_fics(data_dir, source, now="2026-03-15T12:00:00Z")
    month = _file(data_dir, "2026/03")
    before = month.read_bytes()

    other = game.replace("Nc6", "d6")
    source.games[2026] = [other, fics_game(2, "2026.03.16 15:34:00")]
    result = run_fics(data_dir, source, now="2026-03-17T12:00:00Z")

    assert (result.exit_code, result.found) == (EXIT_OK, 1)
    assert "partida 1 (2026-03-10) · cambios: las jugadas (según ficsgames.org)" in caplog.text
    assert "Nc6" in _rows(data_dir)["1"]["pgn"]
    assert month.read_bytes().startswith(before.rstrip()) and b"d6" not in month.read_bytes()

    # Un fichero que ya tenía la otra versión vuelve a la de la BD.
    month.write_text(month.read_text().replace("Nc6", "d6", 1))
    run_fics(data_dir, source, now="2026-03-18T12:00:00Z")
    assert b"d6" not in month.read_bytes()


def test_unreadable_game_keeps_year_open(data_dir: Path) -> None:
    games = history()
    games[2015].append('[Event "FICS rated blitz game"]\n[White "x"]\n\n1. e4 *\n')
    source = FakeFics(games)
    result = run_fics(data_dir, source, now="2026-03-15T12:00:00Z")
    assert (result.exit_code, result.failed) == (EXIT_ITEMS_FAILED, 1)
    assert "2015" not in (_state(data_dir, done_key(ME)) or "").split(",")
    assert len(_rows(data_dir)) == 5


# ---- conversión ----------------------------------------------------------------- #


def test_conversion_variants_and_unknown_account() -> None:
    zh = FicsGame.parse(fics_game(1, "2016.11.27 10:00:00", event="FICS rated crazyhouse game", tc="180+0")).to_record(ME)
    assert (zh.speed, zh.variant, zh.rated) == ("blitz", "crazyhouse", True)
    fr = FicsGame.parse(fics_game(2, "2016.11.27 10:00:00", event="FICS unrated wild/fr game", tc="900+0")).to_record(ME)
    assert (fr.speed, fr.variant, fr.rated) == ("standard", "chess960", False)
    odd = FicsGame.parse(fics_game(3, "2016.11.27 10:00:00", event="Algo raro", tc="120+0", white_elo="0")).to_record(ME)
    assert (odd.speed, odd.variant, odd.rated, odd.my_rating) == ("lightning", "standard", None, None)
    other = FicsGame.parse(fics_game(4, "2016.11.27 10:00:00", white="x", black="y")).to_record(ME)
    assert (other.my_color, other.my_result, other.my_rating) == (None, None, None)
    rec = FicsGame.parse(fics_game(5, "2016.11.27 10:00:00")).to_record(ME)
    assert rec.raw["move_times_s"] == [0, 0, 7, 65]
    assert rec.raw["tags"]["WhiteRD"] == "38.0"
    with pytest.raises(ValueError):
        FicsGame.parse('[Event "x"]\n\n1. e4 *')


# ---- usuario y CLI ---------------------------------------------------------------- #


def test_find_user_precedence(monkeypatch: pytest.MonkeyPatch) -> None:
    assert client.find_user() is None
    path = client.save_user("MiCuenta")
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert client.find_user() == "MiCuenta"
    monkeypatch.setenv(client.USER_ENV_VAR, "OtraCuenta")
    assert client.find_user() == "OtraCuenta"
    assert client.find_user(path) == "MiCuenta"
    monkeypatch.setenv(client.USER_ENV_VAR, "con_guion")  # FICS: solo letras
    with pytest.raises(SourceError):
        client.find_user()


def test_user_command_checks_with_finger_before_saving(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(client, "connect_telnet", FakeTelnetServer)
    assert cli.main(["user", "noexiste"]) == EXIT_AUTH
    assert client.find_user() is None
    assert cli.main(["user", "micuenta"]) == EXIT_OK
    assert client.find_user() == "MiCuenta"  # como lo escribe FICS


def test_sync_without_user_is_usage_error(tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as e:
        cli.main(["sync", "--data-dir", str(tmp_path / "d"), "--dry-run"])
    assert e.value.code == 2


# ---- telnet --------------------------------------------------------------------- #


def test_finger_over_telnet_block_mode() -> None:
    server = FakeTelnetServer()
    f = client.finger("micuenta", lambda: server)
    assert f.name == "MiCuenta"
    assert f.rated == {"blitz": 1152, "lightning": 3, "bughouse": 5}
    assert f.rated_in_games_db == 1155
    assert server.sent[:3] == ["guest", "", "iset block 1"]
    assert server.sent[3] == "1 finger micuenta" and server.sent[-1] == "quit"
    assert server.closed


def test_finger_errors() -> None:
    with pytest.raises(UserNotFoundError):
        client.finger("noexiste", lambda: FakeTelnetServer())
    # FICS completa prefijos: "micu" daría el finger de MiCuenta.
    with pytest.raises(UserNotFoundError):
        parse_finger(FINGER_ME.replace("\n\r", "\n"), "micu")
    with pytest.raises(SourceError):
        parse_finger("algo inesperado", "micuenta")

    silent = FakeTelnetServer()
    silent.silent = True
    silent.out = b""
    with pytest.raises(ServerError):
        with FicsTelnet(lambda: silent, timeout=0.05):
            pass

    def refuse() -> Any:
        raise ConnectionRefusedError

    with pytest.raises(ServerError):
        client.finger("micuenta", refuse)


# ---- cliente web ---------------------------------------------------------------- #


def _zip(text: str, name: str = "ficsgamesdb_micuenta_2026_movetimes.pgn") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(name, text.encode())
    return buf.getvalue()


class FakeResponse:
    def __init__(self, status: int, body: bytes = b"", cookie: bool = False) -> None:
        self.status_code = status
        self.headers: dict[str, str] = {}
        self.content = body
        self.text = body.decode("utf-8", "replace")
        self.cookie = cookie


class FakeSession:
    def __init__(self, *responses: FakeResponse) -> None:
        self.responses = list(responses)
        self.cookies = requests.cookies.RequestsCookieJar()
        self.calls: list[tuple[str, dict[str, str] | None]] = []

    def get(self, url: str, *, params: dict[str, str] | None = None, timeout: float, allow_redirects: bool) -> FakeResponse:
        assert allow_redirects is False
        self.calls.append((url, params))
        resp = self.responses.pop(0)
        if resp.cookie:
            self.cookies.set("fv", "abc")
        return resp


def test_web_client_gets_cookie_then_zip() -> None:
    pgn = fics_game(1, "2026.03.10 15:34:00").replace("\n", "\r\n")
    session = FakeSession(FakeResponse(200, b"<html>", cookie=True), FakeResponse(200, _zip(pgn)), FakeResponse(200, _zip(pgn)))
    web = FicsWebClient(session=session)  # type: ignore[arg-type]
    assert web.year("MiCuenta", 2026) == pgn
    assert web.year("MiCuenta", 2025) == pgn  # la cookie se reutiliza
    assert [c[0] for c in session.calls] == [
        "https://www.ficsgames.org/",
        "https://www.ficsgames.org/download/games",
        "https://www.ficsgames.org/download/games",
    ]
    assert session.calls[1][1] == {"gametype": "11", "player": "MiCuenta", "year": "2026", "month": "0", "movetimes": "1"}


def test_web_client_renews_expired_cookie_once() -> None:
    pgn = fics_game(1, "2026.03.10 15:34:00")
    session = FakeSession(
        FakeResponse(200, b"", cookie=True), FakeResponse(302), FakeResponse(200, b"", cookie=True), FakeResponse(200, _zip(pgn))
    )
    assert FicsWebClient(session=session).year("MiCuenta", 2026) == pgn  # type: ignore[arg-type]

    session = FakeSession(*(FakeResponse(200, b"", cookie=True) if i % 2 == 0 else FakeResponse(302) for i in range(4)))
    with pytest.raises(SourceError, match="redirige"):
        FicsWebClient(session=session).year("MiCuenta", 2026)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("resp", "outcome"),
    [
        (FakeResponse(404, b"<p>No games of micuenta found in 1999</p>"), None),
        (FakeResponse(404, b"<p>Player zzqq is not in the database</p>"), UserNotFoundError),
        (FakeResponse(404, b"<p>otra cosa</p>"), SourceError),
        (FakeResponse(429), RateLimitedError),
        (FakeResponse(503), ServerError),
        (FakeResponse(403), SourceError),
        (FakeResponse(200, b"<html>no es un zip</html>"), SourceError),
        (FakeResponse(200, _zip("a", "x.txt")), SourceError),
    ],
)
def test_web_client_errors(resp: FakeResponse, outcome: type[Exception] | None) -> None:
    web = FicsWebClient(session=FakeSession(FakeResponse(200, b"", cookie=True), resp))  # type: ignore[arg-type]
    if outcome is None:
        assert web.year("micuenta", 1999) is None
    else:
        with pytest.raises(outcome):
            web.year("micuenta", 1999)


def test_web_client_retry_after() -> None:
    limited = FakeResponse(429)
    limited.headers["Retry-After"] = "120"
    with pytest.raises(RateLimitedError) as e:
        FicsWebClient(session=FakeSession(FakeResponse(200, b"", cookie=True), limited)).year("micuenta", 2026)  # type: ignore[arg-type]
    assert e.value.retry_after == 120
    with pytest.raises(RateLimitedError) as e:
        FicsWebClient(session=FakeSession(FakeResponse(200, b"", cookie=True), FakeResponse(429))).year("micuenta", 2026)  # type: ignore[arg-type]
    assert e.value.retry_after == 300


def test_web_client_network_error_and_bad_name() -> None:
    class Down:
        cookies = requests.cookies.RequestsCookieJar()

        def get(self, *a: Any, **k: Any) -> Any:
            raise requests.ConnectionError("caída")

    with pytest.raises(ServerError):
        FicsWebClient(session=Down()).year("micuenta", 2026)  # type: ignore[arg-type]
    with pytest.raises(SourceError):
        FicsWebClient(session=FakeSession()).year("../x", 2026)  # type: ignore[arg-type]
