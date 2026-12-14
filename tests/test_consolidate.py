"""``python -m trail_harvest consolidate`` y el PGN único de ajedrez (F-035, F-036)."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from trail_harvest import cli
from trail_harvest.common import db
from trail_harvest.common.chess import pgn_tags, split_pgn
from trail_harvest.common.runner import EXIT_OK, EXIT_USAGE
from trail_harvest.config import ConfigError, parse_config
from trail_harvest.consolidate.chess import add_tags, build_chess_pgn
from trail_harvest.consolidate.run import ConsolidateDirError, resolve_dir

LICHESS_PGN = """[Event "Rated blitz game"]
[Site "https://lichess.org/abc"]
[UTCDate "2026.03.05"]
[UTCTime "20:15:00"]
[Result "1-0"]

1. e4 { [%clk 0:05:00] } e5 { [%clk 0:05:00] } 1-0
"""

FICS_PGN = (
    '[Event "FICS rated blitz game"]\r\n[Site "FICS freechess.org"]\r\n'
    '[Date "2026.03.05"]\r\n[Time "12:00:00"]\r\n[Result "0-1"]\r\n\r\n'
    "1. f3 {[%emt 00:00:01]} e5 2. g4 Qh4# 0-1\r\n"
)

CHESS960_PGN = """[Event "Let's Play"]
[Site "Chess.com"]
[Result "1-0"]
[Variant "Chess960"]
[SetUp "1"]
[FEN "rqnkbbrn/pppppppp/8/8/8/8/PPPPPPPP/RQNKBBRN w GAga - 0 1"]

1. e4 e5 1-0
"""


def game(source: str, game_id: str, played_at_utc: str | None, pgn: str | None) -> db.ChessGameRecord:
    return db.ChessGameRecord(
        source=source, game_id=game_id, account="yo", played_at_utc=played_at_utc,
        white="yo", black="rival", my_color="white", result="1-0", my_result="win",
        speed="blitz", time_control="300", rated=True, variant="standard", eco=None,
        opening=None, my_rating=None, opp_rating=None, url=None, pgn=pgn, raw={"id": game_id},
    )  # fmt: skip


def make_data_dir(tmp_path: Path, games: list[db.ChessGameRecord]) -> Path:
    data = tmp_path / "data"
    conn = db.connect(db.db_path(data))
    db.migrate(conn)
    db.insert_chess_games(conn, games)
    conn.commit()
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.close()
    return data


GAMES = [
    game("lichess", "abc", "2026-03-05T20:15:00Z", LICHESS_PGN),
    game("fics", "740", "2026-03-05T17:00:00Z", FICS_PGN),
    game("chesscom", "daily/1", "2025-01-01T10:00:00Z", CHESS960_PGN),
]


def consolidate(data: Path, *extra: str, config: Path | None = None) -> int:
    argv = ["consolidate", "--data-dir", str(data), *extra]
    if config is not None:
        argv += ["--config", str(config)]
    else:
        argv += ["--config", str(data.parent / "no-config.toml")]
        (data.parent / "no-config.toml").write_text("", encoding="utf-8")
    return cli.main(argv)


def snapshot(data: Path) -> dict[str, str]:
    """Hash de todo lo que hay en data/ salvo lo consolidado y los logs."""
    return {
        str(p.relative_to(data)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(data.rglob("*"))
        if p.is_file() and p.relative_to(data).parts[0] not in ("consolidate", "logs")
    }


# ---- etiquetas ----------------------------------------------------------- #


def test_add_tags_only_adds_missing_and_keeps_the_rest() -> None:
    out = add_tags(LICHESS_PGN, [("Platform", "lichess"), ("UTCDate", "1999.01.01")])
    tags = pgn_tags(out)
    assert tags["Platform"] == "lichess"
    assert tags["UTCDate"] == "2026.03.05"  # la que traía no se sobrescribe
    assert out.endswith("1. e4 { [%clk 0:05:00] } e5 { [%clk 0:05:00] } 1-0")
    assert '[Result "1-0"]\n[Platform "lichess"]\n\n1. e4' in out


def test_add_tags_escapes_and_handles_pgn_without_header() -> None:
    out = add_tags("1. e4 *", [("PlatformGameId", 'a"b\\c')])
    assert out == '[PlatformGameId "a\\"b\\\\c"]\n\n1. e4 *'


# ---- PGN único ----------------------------------------------------------- #


def test_build_orders_by_utc_and_adds_platform_tags(tmp_path: Path) -> None:
    data = make_data_dir(tmp_path, GAMES)
    conn = db.connect(db.db_path(data), readonly=True)
    pgn = build_chess_pgn(conn)
    conn.close()
    chunks = split_pgn(pgn.data.decode())
    assert pgn.games == 3 and pgn.by_source == {"chesscom": 1, "fics": 1, "lichess": 1}
    assert [pgn_tags(c)["PlatformGameId"] for c in chunks] == ["daily/1", "740", "abc"]
    fics = pgn_tags(chunks[1])
    assert fics["Platform"] == "fics"
    assert (fics["UTCDate"], fics["UTCTime"]) == ("2026.03.05", "17:00:00")
    assert fics["Time"] == "12:00:00"  # la hora del servidor queda como estaba
    assert "\r" not in chunks[1]
    c960 = pgn_tags(chunks[0])
    assert (c960["Variant"], c960["SetUp"]) == ("Chess960", "1")
    assert c960["FEN"].endswith("w GAga - 0 1")


def test_games_without_pgn_are_skipped(tmp_path: Path) -> None:
    data = make_data_dir(tmp_path, [*GAMES, game("lichess", "nopgn", "2026-01-01T00:00:00Z", None)])
    conn = db.connect(db.db_path(data), readonly=True)
    pgn = build_chess_pgn(conn)
    conn.close()
    assert (pgn.games, pgn.skipped) == (3, 1)


# ---- consolidate --------------------------------------------------------- #


def test_consolidate_writes_then_only_when_changed(tmp_path: Path) -> None:
    data = make_data_dir(tmp_path, GAMES)
    before = snapshot(data)
    out = data / "consolidate" / "chess.pgn"

    assert consolidate(data) == EXIT_OK
    assert len(split_pgn(out.read_text())) == 3
    assert snapshot(data) == before  # no toca la BD ni lo descargado

    out.write_bytes(out.read_bytes())  # mismo contenido
    mtime = out.stat().st_mtime_ns
    assert consolidate(data) == EXIT_OK
    assert out.stat().st_mtime_ns == mtime  # sin cambios: no se reescribe

    conn = db.connect(db.db_path(data))
    db.insert_chess_games(conn, [game("lichess", "new", "2026-12-01T00:00:00Z", LICHESS_PGN)])
    conn.commit()
    conn.close()
    assert consolidate(data) == EXIT_OK
    assert len(split_pgn(out.read_text())) == 4


def test_consolidate_full_rewrites(tmp_path: Path) -> None:
    data = make_data_dir(tmp_path, GAMES)
    out = data / "consolidate" / "chess.pgn"
    assert consolidate(data) == EXIT_OK
    content = out.read_bytes()
    out.unlink()
    out.write_bytes(content)
    inode = out.stat().st_ino
    assert consolidate(data, "--full") == EXIT_OK
    assert out.stat().st_ino != inode  # escritura atómica: fichero nuevo
    assert out.read_bytes() == content


def test_consolidate_dry_run_writes_nothing(tmp_path: Path) -> None:
    data = make_data_dir(tmp_path, GAMES)
    assert consolidate(data, "--dry-run") == EXIT_OK
    assert not (data / "consolidate").exists()
    assert not (data / "logs").exists()


def test_consolidate_without_db_fails(tmp_path: Path) -> None:
    (tmp_path / "data").mkdir()
    assert consolidate(tmp_path / "data") == EXIT_USAGE


def test_consolidate_without_games_creates_nothing(tmp_path: Path) -> None:
    data = make_data_dir(tmp_path, [])
    assert consolidate(data) == EXIT_OK
    assert not (data / "consolidate" / "chess.pgn").exists()


def test_consolidate_dir_from_config(tmp_path: Path) -> None:
    data = make_data_dir(tmp_path, GAMES)
    config = tmp_path / "config.toml"
    config.write_text('consolidate_dir = "derivado"\n', encoding="utf-8")
    assert consolidate(data, config=config) == EXIT_OK
    assert (data / "derivado" / "chess.pgn").exists()
    assert not (data / "consolidate").exists()


# ---- directorio de consolidación ----------------------------------------- #


def test_resolve_dir_default_relative_and_absolute(tmp_path: Path) -> None:
    assert resolve_dir(tmp_path, None) == tmp_path / "consolidate"
    assert resolve_dir(tmp_path, Path("otro/sitio")) == tmp_path / "otro" / "sitio"
    assert resolve_dir(tmp_path, tmp_path.parent / "fuera") == tmp_path.parent / "fuera"


@pytest.mark.parametrize("bad", [".", "chess", "chess/x", "garmin", "strava/a/b", "logs"])
def test_resolve_dir_refuses_sync_dirs(tmp_path: Path, bad: str) -> None:
    with pytest.raises(ConsolidateDirError):
        resolve_dir(tmp_path, Path(bad))


def test_config_consolidate_dir() -> None:
    assert parse_config({"consolidate_dir": "x"}).consolidate_dir == Path("x")
    assert parse_config({}).consolidate_dir is None
    with pytest.raises(ConfigError):
        parse_config({"consolidate_dir": 3})
    with pytest.raises(ConfigError):
        parse_config({"lichess": {"consolidate_dir": "x"}})

