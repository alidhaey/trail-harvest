"""Esquema v3 (``chess_games``) y utilidades comunes de ajedrez (F-009)."""

from __future__ import annotations

import dataclasses
import json
import sqlite3
from pathlib import Path

import pytest

from trail_harvest.common import chess, db


def _record(game_id: str = "abcd1234", **changes: object) -> db.ChessGameRecord:
    base = db.ChessGameRecord(
        source="lichess",
        game_id=game_id,
        account="MiCuenta",
        played_at_utc="2026-03-05T20:15:00Z",
        white="MiCuenta",
        black="rival",
        my_color="white",
        result="1-0",
        my_result="win",
        speed="blitz",
        time_control="300+3",
        rated=True,
        variant="standard",
        eco="C20",
        opening="King's Pawn Game",
        my_rating=1650,
        opp_rating=1620,
        url=f"https://lichess.org/{game_id}",
        pgn='[Event "Rated blitz game"]\n\n1. e4 e5 1-0\n',
        raw={"id": game_id, "speed": "blitz"},
        raw_path="chess/lichess/micuenta/2026/03.ndjson",
    )
    return dataclasses.replace(base, **changes)  # type: ignore[arg-type]


@pytest.fixture
def conn(tmp_path: Path) -> sqlite3.Connection:
    c = db.connect(tmp_path / "trail-harvest.db")
    db.migrate(c)
    return c


def test_schema_version_is_4() -> None:
    assert db.SCHEMA_VERSION == 4


def test_migration_from_v2_keeps_data(tmp_path: Path) -> None:
    c = db.connect(tmp_path / "trail-harvest.db")
    for version in range(2):
        c.executescript(f"BEGIN;\n{db.MIGRATIONS[version]}\nPRAGMA user_version = {version + 1};\nCOMMIT;")
    c.execute(
        "INSERT INTO activities (source, activity_id, summary_json, first_seen_at, origin) "
        "VALUES ('strava', '7', '{}', '2026-01-01T00:00:00Z', 'polar')"
    )
    c.execute("INSERT INTO sync_state (source, key, value, updated_at) VALUES ('garmin', 'k', 'v', 'x')")
    c.commit()

    assert db.migrate(c) == db.SCHEMA_VERSION
    assert tuple(c.execute("SELECT activity_id, origin FROM activities").fetchone()) == ("7", "polar")
    assert db.get_state(c, "garmin", "k") == "v"
    assert c.execute("SELECT COUNT(*) FROM chess_games").fetchone()[0] == 0
    c.close()


def test_insert_is_idempotent(conn: sqlite3.Connection) -> None:
    with conn:
        assert db.insert_chess_games(conn, [_record("a"), _record("b")], now="2026-12-13T10:00:00Z") == 2
    with conn:
        # Repetida (p. ej. al volver a pedir el mes en curso de Chess.com): se ignora.
        assert db.insert_chess_games(conn, [_record("b", result="0-1"), _record("c")]) == 1
    assert db.chess_game_count(conn, "lichess") == 3
    assert db.chess_game_count(conn, "lichess", "MiCuenta") == 3
    assert db.chess_game_count(conn, "chesscom") == 0
    assert db.known_game_ids(conn, "lichess", ["a", "x", "c"]) == {"a", "c"}
    assert db.known_game_ids(conn, "chesscom", ["a"]) == set()
    assert db.insert_chess_games(conn, []) == 0

    row = conn.execute("SELECT * FROM chess_games WHERE game_id = 'b'").fetchone()
    assert row["result"] == "1-0"  # la primera versión se conserva
    assert row["rated"] == 1
    assert row["fetched_at"] == "2026-12-13T10:00:00Z"
    assert json.loads(row["raw_json"]) == {"id": "b", "speed": "blitz"}
    assert row["raw_path"] == "chess/lichess/micuenta/2026/03.ndjson"


def test_same_id_on_two_platforms(conn: sqlite3.Connection) -> None:
    with conn:
        n = db.insert_chess_games(conn, [_record("123"), _record("123", source="chesscom")])
    assert n == 2


def test_nullable_fields(conn: sqlite3.Connection) -> None:
    rec = _record(
        "unfinished", my_color=None, result="*", my_result=None, rated=None, pgn=None,
        eco=None, opening=None, my_rating=None, opp_rating=None, raw_path=None,
    )  # fmt: skip
    with conn:
        assert db.insert_chess_games(conn, [rec]) == 1
    assert conn.execute("SELECT rated FROM chess_games").fetchone()[0] is None


@pytest.mark.parametrize(
    "changes",
    [{"my_color": "blanco"}, {"my_result": "won"}],
)
def test_check_constraints(conn: sqlite3.Connection, changes: dict[str, str]) -> None:
    with pytest.raises(sqlite3.IntegrityError), conn:
        db.insert_chess_games(conn, [_record(**changes)])  # type: ignore[arg-type]


# ---- utilidades --------------------------------------------------------------- #


def test_my_color_ignores_case() -> None:
    assert chess.my_color("micuenta", "MiCuenta", "rival") == "white"
    assert chess.my_color("MICUENTA", "rival", "micuenta") == "black"
    assert chess.my_color("otro", "MiCuenta", "rival") is None
    assert chess.my_color("x", None, None) is None


@pytest.mark.parametrize(
    ("result", "color", "expected"),
    [
        ("1-0", "white", "win"),
        ("1-0", "black", "loss"),
        ("0-1", "black", "win"),
        ("0-1", "white", "loss"),
        ("1/2-1/2", "black", "draw"),
        ("*", "white", None),
        ("1-0", None, None),
        (None, "white", None),
    ],
)
def test_my_result(result: str | None, color: str | None, expected: str | None) -> None:
    assert chess.my_result(result, color) == expected


def test_pgn_result_and_epoch() -> None:
    assert chess.pgn_result("white") == "1-0"
    assert chess.pgn_result("black") == "0-1"
    assert chess.pgn_result(None) == "1/2-1/2"
    assert chess.pgn_result("white", finished=False) == "*"
    assert chess.epoch_to_iso(1_741_205_700) == "2025-03-05T20:15:00Z"
    assert chess.epoch_to_iso(1_741_205_700_123 / 1000) == "2025-03-05T20:15:00Z"
    assert chess.epoch_to_iso(None) is None


def test_raw_rel_path() -> None:
    assert chess.raw_rel_path("lichess", "MiCuenta", "2026-03-05T20:15:00Z", "ndjson") == (
        "chess/lichess/micuenta/2026/03.ndjson"
    )
    assert chess.raw_rel_path("chesscom", "x", None, "json") == "chess/chesscom/x/unknown.json"


def test_merge_ndjson(tmp_path: Path) -> None:
    path = tmp_path / "chess" / "lichess" / "micuenta" / "2026" / "03.ndjson"
    assert chess.merge_ndjson(path, [b'{"id": "a", "n": 1}', b'{"id": "b"}', b""]) == 2
    # Repetidas e ilegibles se ignoran; las existentes no se tocan.
    assert chess.merge_ndjson(path, [b'{"id": "a", "n": 2}', b"no-json", b'{"id": "c"}\n']) == 1
    assert path.read_bytes().splitlines() == [b'{"id": "a", "n": 1}', b'{"id": "b"}', b'{"id": "c"}']
    assert chess.merge_ndjson(path, [b'{"id": "c"}']) == 0
    assert [p.name for p in path.parent.iterdir()] == ["03.ndjson"]  # sin temporales
