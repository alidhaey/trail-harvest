"""``python -m trail_harvest status`` (F-043): estado global en solo lectura."""

from __future__ import annotations

import io
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from trail_harvest import cli, status
from trail_harvest.common import db
from trail_harvest.common.fsutil import RunLock
from trail_harvest.common.runner import EXIT_OK, EXIT_USAGE

from .test_verify import close, connect, make_data_dir, snapshot

NOW = datetime(2026, 12, 23, 20, 0, 0, tzinfo=UTC)


def add_run(data: Path, source: str, started: str, finished: str | None, exit_code: int | None, *,
            found: int = 0, downloaded: int = 0, failed: int = 0, reason: str | None = None,
            mode: str = "sync") -> None:  # fmt: skip
    conn = connect(data)
    with conn:
        conn.execute(
            "INSERT INTO sync_runs (source, started_at, finished_at, mode, found, downloaded, failed, "
            "stopped_reason, exit_code) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (source, started, finished, mode, found, downloaded, failed, reason, exit_code),
        )
    close(data, conn)


def make_backup(root: Path, stamp: str, created_at: str, *, errors: list[str] | None = None) -> None:
    snap = root / "snapshots" / stamp
    snap.mkdir(parents=True)
    manifest = {
        "format": 1,
        "created_at": created_at,
        "database": {"schema_version": db.SCHEMA_VERSION},
        "files": {"total": 7, "corrupt": []},
        "errors": errors or [],
    }
    (snap / "manifest.json").write_text(json.dumps(manifest))


def collect(data: Path, **kw: Any) -> dict[str, Any]:
    kw.setdefault("consolidate_dir", data / "consolidate")
    return status.collect(data, now=NOW, **kw)


def attention(st: dict[str, Any], *, backup: bool = True) -> set[str]:
    """Comprobaciones en «Requiere atención»; ``backup=False`` quita el aviso de que no hay backup_dir."""
    checks = {a["check"] for a in st["attention"]}
    return checks if backup else checks - {"backup.not_configured"}


@pytest.fixture
def data(tmp_path: Path) -> Path:
    d = make_data_dir(tmp_path)
    for source in ("garmin", "strava", "lichess", "chesscom", "fics"):
        add_run(d, source, "2026-12-23T14:12:00Z", "2026-12-23T14:12:05Z", 0, found=1, downloaded=1)
    return d


# ---- contenido ------------------------------------------------------------ #


def test_counts_per_source(data: Path, tmp_path: Path) -> None:
    make_backup(tmp_path / "bk", "2026-12-23T190000Z", "2026-12-23T19:00:00Z")
    st = collect(data, backup_dir=tmp_path / "bk")
    assert st["database"] | {"size_bytes": 0} == {
        "schema_version": db.SCHEMA_VERSION, "schema": "current", "expected_schema_version": db.SCHEMA_VERSION,
        "size_bytes": 0, "read_immutable": True,
    }  # fmt: skip
    assert st["running"] == []
    garmin, strava = st["sources"]["garmin"]["activities"], st["sources"]["strava"]["activities"]
    assert (garmin["total"], garmin["downloaded"], garmin["linked_from_strava"]) == (1, 1, 1)
    assert (strava["total"], strava["downloaded"], strava["linked"], strava["without_files"]) == (2, 1, 1, 1)
    assert strava["linked_downloaded"] == 0
    assert st["sources"]["fics"]["games"] == {"total": 1, "provisional": 0, "no_pgn": 0, "newest_played_utc": "2026-03-05T20:15:00Z"}
    assert st["consolidation"]["status"] == "up_to_date" and st["consolidation"]["games_file"] == 3
    assert st["backup"]["status"] == "ok" and st["backup"]["last"]["files_total"] == 7
    assert set(st["space"]) >= {"garmin", "strava", "chess", "consolidate", "database", "total"}
    assert st["attention"] == []


def test_linked_that_also_has_files(data: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Como las dos de Strava de una multideporte: descargadas y después enlazadas."""
    conn = connect(data)
    with conn:
        db.add_link(conn, "strava", "222", "garmin", "111", "external_id")
    close(data, conn)
    strava = collect(data)["sources"]["strava"]["activities"]
    assert (strava["linked"], strava["linked_downloaded"]) == (2, 1)
    assert status.run_status(data, now=NOW, consolidate_dir=data / "consolidate") == EXIT_OK
    assert "1 enlazadas también tienen sus ficheros" in capsys.readouterr().out


def test_runs_last_last_ok_and_unfinished(data: Path) -> None:
    add_run(data, "strava", "2026-12-23T15:00:00Z", "2026-12-23T15:20:00Z", 75, reason="rate_limit")
    add_run(data, "garmin", "2026-12-23T16:00:00Z", None, None)
    add_run(data, "lichess", "2026-12-23T17:00:00Z", None, None, mode="dry-run")  # no cuenta
    st = collect(data)
    strava = st["sources"]["strava"]["runs"]
    assert strava["last"]["state"] == "failed" and strava["last"]["duration_s"] == 1200
    assert strava["last"]["result"] == "límite o servicio no disponible"
    assert strava["last_ok"]["finished_at"] == "2026-12-23T14:12:05Z"
    assert st["sources"]["garmin"]["runs"]["last"]["state"] == "unfinished"
    assert st["sources"]["lichess"]["runs"]["last"]["state"] == "ok"
    assert attention(st, backup=False) == {"sync.failed", "sync.unfinished"}


def test_running_sync_is_not_unfinished(data: Path) -> None:
    add_run(data, "strava", "2026-12-23T16:00:00Z", None, None)
    with RunLock(data / ".lock-strava"):
        st = collect(data)
    assert st["running"] == [".lock-strava"]
    assert st["sources"]["strava"]["runs"]["last"]["state"] == "running"
    assert "sync.unfinished" not in attention(st)


def test_stale_and_never_ok(tmp_path: Path) -> None:
    d = make_data_dir(tmp_path)
    add_run(d, "garmin", "2026-12-01T10:00:00Z", "2026-12-01T10:05:00Z", 0)
    add_run(d, "strava", "2026-12-23T10:00:00Z", "2026-12-23T10:05:00Z", 3, reason="auth_required")
    st = collect(d)
    found = {a["check"]: a["message"] for a in st["attention"]}
    assert "22 días" in found["sync.stale"]
    assert "sync.never_ok" in found and "sync.failed" in found
    # lichess, chesscom y fics no tienen ejecuciones: no se pide nada de ellas.
    assert not any(m.startswith(("lichess", "chesscom", "fics")) for m in found.values())


def test_errors_gamebot_and_no_pgn(data: Path) -> None:
    conn = connect(data)
    with conn:
        db.insert_pending(conn, [db.ActivityRecord("garmin", "9", "2024-06-01T08:00:00Z", None, "running", None, None, None, {})])
        conn.execute("UPDATE activities SET status = 'error', attempts = 5 WHERE activity_id = '9'")
        conn.execute("UPDATE chess_games SET raw_json = '{\"via\": \"gamebot\"}' WHERE source = 'fics'")
        conn.execute("UPDATE chess_games SET pgn = NULL WHERE source = 'lichess'")
    close(data, conn)
    st = collect(data)
    assert st["sources"]["garmin"]["activities"]["error_exhausted"] == 1
    assert st["sources"]["fics"]["games"]["provisional"] == 1
    assert attention(st, backup=False) == {"activities.error_exhausted", "games.no_pgn", "consolidate.stale"}


def test_consolidation_missing(data: Path) -> None:
    (data / "consolidate" / "chess.pgn").unlink()
    st = collect(data)
    assert st["consolidation"]["status"] == "missing"
    assert "consolidate.missing" in attention(st)


# ---- backup --------------------------------------------------------------- #


def test_backup_states(data: Path, tmp_path: Path) -> None:
    assert collect(data)["backup"] == {"status": "not_configured"}
    assert "backup.not_configured" in attention(collect(data))
    missing = collect(data, backup_dir=tmp_path / "usb-sin-montar")
    assert missing["backup"]["status"] == "unreachable"
    assert not {a for a in attention(missing) if a.startswith("backup")}  # un USB desenchufado es normal
    (tmp_path / "vacio").mkdir()
    assert collect(data, backup_dir=tmp_path / "vacio")["backup"]["status"] == "none"
    make_backup(tmp_path / "bk", "2026-11-01T100000Z", "2026-11-01T10:00:00Z")
    make_backup(tmp_path / "bk", "2026-11-02T100000Z", "2026-11-02T10:00:00Z", errors=["x: sha256"])
    (tmp_path / "bk" / "snapshots" / ".tmp-a-medias").mkdir()
    st = collect(data, backup_dir=tmp_path / "bk")
    assert st["backup"]["snapshots"] == 2 and st["backup"]["last"]["snapshot"] == "2026-11-02T100000Z"
    assert {"backup.stale", "backup.errors"} <= attention(st)


def test_backup_manifest_unreadable(data: Path, tmp_path: Path) -> None:
    (tmp_path / "bk" / "snapshots" / "2026-12-23T100000Z").mkdir(parents=True)
    st = collect(data, backup_dir=tmp_path / "bk")
    assert st["backup"]["status"] == "unreadable" and "backup.unreadable" in attention(st)


# ---- solo lectura, esquema, filtros y salida ------------------------------- #


def test_does_not_write_anything(data: Path, capsys: pytest.CaptureFixture[str]) -> None:
    before = snapshot(data)
    (data.parent / "no-config.toml").write_text("")
    assert cli.main(["status", "--data-dir", str(data), "--config", str(data.parent / "no-config.toml"), "-v"]) == EXIT_OK
    assert snapshot(data) == before
    out = capsys.readouterr().out
    assert "Requiere atención" in out and "chess.pgn al día (3 partidas)" in out


def test_old_and_new_schema(tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir()
    conn = sqlite3.connect(db.db_path(data))
    conn.executescript(db.MIGRATIONS[0] + "PRAGMA user_version = 1;")
    conn.close()
    st = collect(data)
    assert st["database"]["schema"] == "older" and st["sources"] == {}
    conn = sqlite3.connect(db.db_path(data))
    conn.execute("PRAGMA user_version = 99")
    conn.close()
    st = collect(data)
    assert st["database"]["schema"] == "newer" and "db.schema" in attention(st)


def test_source_filter(data: Path) -> None:
    st = collect(data, sources=["lichess"])
    assert list(st["sources"]) == ["lichess"]


def test_no_db(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "vacia").mkdir()
    (tmp_path / "c.toml").write_text("")
    assert cli.main(["status", "--data-dir", str(tmp_path / "vacia"), "--config", str(tmp_path / "c.toml")]) == EXIT_USAGE
    assert "no hay BD" in capsys.readouterr().err


def test_exit_zero_even_with_attention(data: Path) -> None:
    add_run(data, "strava", "2026-12-23T15:00:00Z", "2026-12-23T15:20:00Z", 1)
    buf = io.StringIO()
    assert status.run_status(data, out=buf, now=NOW, consolidate_dir=data / "consolidate") == EXIT_OK
    assert "strava: la última ejecución terminó con fallos" in buf.getvalue()


def test_json_is_stable_and_complete(data: Path) -> None:
    outs = []
    for _ in range(2):
        buf = io.StringIO()
        assert status.run_status(data, as_json=True, out=buf, now=NOW, consolidate_dir=data / "consolidate") == EXIT_OK
        outs.append(json.loads(buf.getvalue()))
    assert outs[0] == outs[1]
    doc = outs[0]
    assert doc["format"] == status.STATUS_FORMAT and doc["generated_at"] == "2026-12-23T20:00:00Z"
    assert set(doc) == {"format", "generated_at", "data_dir", "database", "running", "sources",
                        "consolidation", "backup", "space", "attention"}  # fmt: skip
    assert set(doc["sources"]["garmin"]["runs"]) == {"total", "unfinished", "last", "last_ok", "recent"}
