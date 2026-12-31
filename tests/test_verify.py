"""``python -m trail_harvest verify`` (F-040): comprobación de integridad, solo lectura."""

from __future__ import annotations

import hashlib
import io
import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from trail_harvest import cli, verify
from trail_harvest.common import db
from trail_harvest.common.fsutil import RunLock
from trail_harvest.common.runner import EXIT_ITEMS_FAILED, EXIT_OK, EXIT_USAGE
from trail_harvest.consolidate.chess import build_chess_pgn

from .strava_fakes import strava_activity

PGN_LICHESS = '[Event "Rated blitz game"]\n[Site "https://lichess.org/abc"]\n[Result "1-0"]\n\n1. e4 e5 1-0'
PGN_CHESSCOM = '[Event "Live Chess"]\n[Site "Chess.com"]\n[Result "0-1"]\n\n1. d4 d5 0-1'
PGN_FICS = '[Event "FICS rated blitz game"]\n[FICSGamesDBGameNo "555"]\n[Result "1/2-1/2"]\n\n1. c4 c5 1/2-1/2'

GARMIN_DIR = "garmin/activities/2024/05/111"
STRAVA_DIR = "strava/activities/2018/05/222"
LICHESS_RAW = "chess/lichess/yo/2026/03.ndjson"
CHESSCOM_RAW = "chess/chesscom/yo/2026/03.json"
FICS_RAW = "chess/fics/yo/2010/08.pgn"
CHESS_PGN = "consolidate/chess.pgn"


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def game(source: str, game_id: str, pgn: str | None, raw_path: str, raw: dict[str, Any]) -> db.ChessGameRecord:
    return db.ChessGameRecord(
        source=source, game_id=game_id, account="yo", played_at_utc="2026-03-05T20:15:00Z",
        white="yo", black="rival", my_color="white", result="1-0", my_result="win",
        speed="blitz", time_control="300", rated=True, variant="standard", eco=None,
        opening=None, my_rating=None, opp_rating=None, url=None, pgn=pgn, raw=raw,
        raw_path=raw_path,
    )  # fmt: skip


def connect(data: Path) -> sqlite3.Connection:
    conn = db.connect(db.db_path(data))
    db.migrate(conn)
    return conn


def close(data: Path, conn: sqlite3.Connection) -> None:
    """Cierra como una sync que termina: sin -wal ni -shm."""
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.close()
    for suffix in ("-wal", "-shm"):
        Path(f"{db.db_path(data)}{suffix}").unlink(missing_ok=True)


def make_data_dir(tmp_path: Path) -> Path:
    """Carpeta sana: Garmin con original, una exclusiva de Strava, una de
    Strava enlazada a la de Garmin, una partida de cada fuente de ajedrez con
    su fichero mensual y el ``chess.pgn`` consolidado al día."""
    data = tmp_path / "data"
    data.mkdir(mode=0o700)
    files = {
        f"{GARMIN_DIR}/original.fit": b"FIT" + bytes(range(256)) * 4,
        f"{GARMIN_DIR}/summary.json": b'{"activityId": 111}\n',
        f"{STRAVA_DIR}/activity.json": b'{"id": 222}\n',
        f"{STRAVA_DIR}/summary.json": b'{"id": 222, "summary": true}\n',
        LICHESS_RAW: json.dumps({"id": "abc", "pgn": PGN_LICHESS}).encode() + b"\n",
        CHESSCOM_RAW: json.dumps({"games": [{"url": "https://www.chess.com/game/live/123", "pgn": PGN_CHESSCOM}]}).encode(),
        FICS_RAW: (PGN_FICS + "\n\n").encode(),
    }
    for rel, content in files.items():
        (data / rel).parent.mkdir(parents=True, exist_ok=True)
        (data / rel).write_bytes(content)
    (data / ".lock").write_text("1\n")
    (data / ".lock-strava").write_text("1\n")

    conn = connect(data)
    strava_linked = strava_activity(333, "2024-05-01T08:00:00Z", external_id="garmin_push_111")
    with conn:
        db.insert_pending(
            conn,
            [
                db.ActivityRecord("garmin", "111", "2024-05-01T08:00:00Z", "2024-05-01T10:00:00", "running", "r", 1.0, 3600.0, {}),
                db.ActivityRecord("strava", "222", "2018-05-01T08:00:00Z", "2018-05-01T10:00:00", "Ride", "s", 1.0, 60.0,
                                  strava_activity(222, "2018-05-01T08:00:00Z", sport="Ride")),
                db.ActivityRecord("strava", "333", "2024-05-01T08:00:00Z", "2024-05-01T10:00:00", "Run", "l", 1.0, 3600.0,
                                  strava_linked),
            ],
        )  # fmt: skip
        db.insert_chess_games(
            conn,
            [
                game("lichess", "abc", PGN_LICHESS, LICHESS_RAW, {"id": "abc"}),
                game("chesscom", "live/123", PGN_CHESSCOM, CHESSCOM_RAW, {"url": "https://www.chess.com/game/live/123"}),
                game("fics", "555", PGN_FICS, FICS_RAW, {"via": "web"}),
            ],
        )
    for source, aid, local, rels in (
        ("garmin", "111", GARMIN_DIR, [("original_fit", f"{GARMIN_DIR}/original.fit"), ("summary", f"{GARMIN_DIR}/summary.json")]),
        ("strava", "222", STRAVA_DIR, [("detail", f"{STRAVA_DIR}/activity.json"), ("summary", f"{STRAVA_DIR}/summary.json")]),
    ):  # fmt: skip
        records = [db.FileRecord(fmt, rel, len(files[rel]), sha(files[rel]), "done") for fmt, rel in rels]
        if source == "garmin":
            records.append(db.FileRecord("gpx", None, None, None, "unavailable"))
        db.mark_done(conn, source, aid, local_path=local, files=records)
    db.mark_linked(conn, "strava", "333", "garmin", "111", "external_id")
    (data / "consolidate").mkdir()
    (data / CHESS_PGN).write_bytes(build_chess_pgn(conn).data)
    close(data, conn)
    return data


def snapshot(root: Path) -> dict[str, tuple[bytes | None, int]]:
    """Contenido y mtime de todo (ficheros y carpetas) bajo ``root``."""
    out: dict[str, tuple[bytes | None, int]] = {}
    for p in sorted(root.rglob("*")):
        st = p.lstat()
        out[p.relative_to(root).as_posix()] = (p.read_bytes() if p.is_file() else None, st.st_mtime_ns)
    return out


def check(data: Path, **kw: Any) -> verify.Report:
    return verify.verify(data, consolidate_dir=data / "consolidate", **kw)


def checks(report: verify.Report, level: str | None = None) -> dict[str, int]:
    out: dict[str, int] = {}
    for f in report.findings:
        if level is None or f.level == level:
            out[f.check] = out.get(f.check, 0) + 1
    return out


def run(data: Path, *extra: str) -> int:
    (data.parent / "no-config.toml").write_text("", encoding="utf-8")
    return cli.main(["verify", "--data-dir", str(data), "--config", str(data.parent / "no-config.toml"), *extra])


@pytest.fixture
def data(tmp_path: Path) -> Path:
    return make_data_dir(tmp_path)


# ---- carpeta sana y solo lectura ----------------------------------------- #


def test_healthy_dir_has_no_findings(data: Path) -> None:
    report = check(data)
    assert report.totals() == {"error": 0, "warning": 0, "info": 0, "expected": 2}
    assert checks(report, "expected") == {"file.unavailable": 1, "activity.linked": 1}
    assert report.checked["files"] == 4 and report.checked["files_hashed"] == 4
    assert report.checked["links"] == 1
    assert report.checked["games_lichess"] == report.checked["games_chesscom"] == report.checked["games_fics"] == 1
    assert report.exit_code(strict=True) == EXIT_OK


def test_does_not_write_anything(data: Path, capsys: pytest.CaptureFixture[str]) -> None:
    before = snapshot(data)
    assert run(data, "--full") == EXIT_OK
    assert snapshot(data) == before  # ni -wal, ni -shm, ni log, ni lock
    assert "Todo correcto" in capsys.readouterr().out


def test_empty_wal_left_behind_is_read_immutable(data: Path) -> None:
    """Un -wal vacío de una sesión anterior (como B-001) no obliga a abrir en ro."""
    wal = Path(f"{db.db_path(data)}-wal")
    wal.write_bytes(b"")
    before = snapshot(data)
    report = check(data)
    assert "db.wal" not in checks(report)
    assert snapshot(data) == before


def test_no_db_is_usage_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "vacia").mkdir()
    assert run(tmp_path / "vacia") == EXIT_USAGE
    assert "no hay BD" in capsys.readouterr().err


# ---- ficheros ------------------------------------------------------------- #


def test_corrupt_file_same_size(data: Path) -> None:
    path = data / GARMIN_DIR / "original.fit"
    content = bytearray(path.read_bytes())
    content[10] ^= 0xFF
    path.write_bytes(bytes(content))
    report = check(data)
    assert checks(report, "error") == {"file.sha256": 1}
    assert report.exit_code(strict=False) == EXIT_ITEMS_FAILED
    # --quick no calcula sha256: solo existencia y tamaño.
    assert checks(check(data, quick=True), "error") == {}


def test_truncated_and_missing_files(data: Path) -> None:
    (data / STRAVA_DIR / "activity.json").write_bytes(b"{")
    (data / GARMIN_DIR / "summary.json").unlink()
    report = check(data, quick=True)
    assert checks(report, "error") == {"file.size": 1, "file.missing": 1}
    paths = {f.path for f in report.findings if f.level == "error"}
    assert paths == {f"{STRAVA_DIR}/activity.json", f"{GARMIN_DIR}/summary.json"}


def test_activity_dir_missing(data: Path) -> None:
    for p in (data / STRAVA_DIR).iterdir():
        p.unlink()
    (data / STRAVA_DIR).rmdir()
    report = check(data)
    assert checks(report, "error") == {"file.missing": 2, "activity.dir_missing": 1}


# ---- actividades y enlaces ------------------------------------------------ #


def test_garmin_without_original(data: Path) -> None:
    conn = connect(data)
    with conn:
        conn.execute("DELETE FROM files WHERE source = 'garmin' AND format = 'original_fit'")
    close(data, conn)
    report = check(data)
    found = checks(report, "warning")
    assert found["activity.no_original"] == 1
    assert found["link.target_no_original"] == 1
    assert found["link.rule_changed"] == 1  # B-009: hoy no se enlazaría
    assert found["orphan.file"] == 1  # el .fit ya no figura en files


def test_errors_pending_and_strict(data: Path) -> None:
    conn = connect(data)
    with conn:
        db.insert_pending(
            conn,
            [
                db.ActivityRecord("garmin", str(n), f"2024-06-0{n}T08:00:00Z", None, "running", None, None, None, {})
                for n in (1, 2, 3)
            ],
        )
        conn.execute("UPDATE activities SET status = 'error', attempts = 5, error_msg = 'HTTP 500' WHERE activity_id = '1'")
        conn.execute("UPDATE activities SET status = 'error', attempts = 2, error_msg = 'HTTP 500' WHERE activity_id = '2'")
    close(data, conn)
    report = check(data)
    assert checks(report, "warning") == {"activity.error_exhausted": 1}
    assert checks(report, "info") == {"activity.error": 1, "activity.pending": 1}
    assert report.exit_code(strict=False) == EXIT_OK
    assert report.exit_code(strict=True) == EXIT_ITEMS_FAILED
    assert run(data, "--strict") == EXIT_ITEMS_FAILED


def test_strava_exclusive_without_detail_or_dir(data: Path) -> None:
    conn = connect(data)
    with conn:
        conn.execute("DELETE FROM files WHERE source = 'strava' AND format = 'detail'")
        db.insert_pending(conn, [db.ActivityRecord("strava", "444", "2019-01-01T08:00:00Z", None, "Run", None, None, None, {})],
                          status="done")  # fmt: skip
    close(data, conn)
    report = check(data)
    assert checks(report, "error") == {"activity.no_detail": 1, "activity.no_files": 1}


def test_multiple_and_shared_links(data: Path) -> None:
    conn = connect(data)
    with conn:
        db.insert_pending(conn, [db.ActivityRecord("garmin", "112", "2024-05-01T12:00:00Z", None, "running", None, None, 3600.0, {})],
                          status="done")  # fmt: skip
        db.add_link(conn, "strava", "333", "garmin", "112", "manual")
        db.insert_pending(conn, [db.ActivityRecord("strava", "334", "2024-05-01T09:00:00Z", None, "Run", None, None, 60.0,
                                                   strava_activity(334, "2024-05-01T09:00:00Z", external_id="garmin_push_111"))],
                          status="done")  # fmt: skip
        db.add_link(conn, "strava", "334", "garmin", "111", "external_id")
    close(data, conn)
    report = check(data)
    found = checks(report)
    assert found["link.multiple"] == 1
    assert found["link.shared_target"] == 1
    assert found["link.target_no_original"] == 1  # 112 no tiene original
    assert "link.rule_changed" not in found  # el manual no se recalcula; 334 sí se enlazaría


# ---- huérfanos ------------------------------------------------------------ #


def test_orphans(data: Path) -> None:
    (data / GARMIN_DIR / "extra.fit").write_bytes(b"x")
    (data / GARMIN_DIR / ".original.fit.abc.tmp").write_bytes(b"x")
    (data / "strava" / "activities" / "2020").mkdir()
    report = check(data)
    assert checks(report, "warning") == {"orphan.file": 1}
    assert checks(report, "info") == {"orphan.tmp": 1, "orphan.empty_dir": 1}
    assert report.exit_code(strict=False) == EXIT_OK


# ---- ajedrez y consolidación ---------------------------------------------- #


def test_game_missing_from_raw_and_raw_game_missing_from_db(data: Path) -> None:
    (data / LICHESS_RAW).write_bytes(json.dumps({"id": "otra"}).encode() + b"\n")
    report = check(data)
    assert checks(report, "error") == {"chess.not_in_raw": 1}
    assert checks(report, "warning") == {"chess.not_in_db": 1}
    assert {(f.check, f.id) for f in report.findings} >= {("chess.not_in_raw", "abc"), ("chess.not_in_db", "otra")}


def test_fics_game_with_other_moves_in_raw(data: Path) -> None:
    path = data / FICS_RAW
    path.write_text(path.read_text().replace("1. ", "1. a3 a6 2. ", 1))
    report = check(data)
    assert checks(report, "warning") == {"chess.raw_differs": 1}


def test_raw_file_missing_or_unreadable(data: Path) -> None:
    (data / CHESSCOM_RAW).unlink()
    (data / FICS_RAW).write_bytes(b'[Event "sin id"]\n\n1. e4 *\n')
    report = check(data)
    assert checks(report, "error") == {"chess.raw_missing": 1, "chess.raw_unreadable": 1}


def test_game_without_pgn_and_consolidated_count(data: Path) -> None:
    conn = connect(data)
    with conn:
        conn.execute("UPDATE chess_games SET pgn = NULL WHERE source = 'fics'")
    close(data, conn)
    report = check(data)
    assert checks(report, "warning") == {"chess.no_pgn": 1, "consolidate.count": 1}


def test_consolidated_missing_or_stale(data: Path) -> None:
    pgn = data / CHESS_PGN
    pgn.write_bytes(pgn.read_bytes().replace(b"1. e4 e5", b"1. e4 c5"))
    assert checks(check(data)) == {"consolidate.stale": 1, "file.unavailable": 1, "activity.linked": 1}
    pgn.unlink()
    assert checks(check(data), "info") == {"consolidate.missing": 1}


# ---- BD ------------------------------------------------------------------- #


def test_schema_newer_stops(data: Path) -> None:
    conn = sqlite3.connect(db.db_path(data))
    conn.execute(f"PRAGMA user_version = {db.SCHEMA_VERSION + 1}")
    conn.close()
    report = check(data)
    assert [f.check for f in report.findings] == ["db.schema"]
    assert report.exit_code(strict=False) == EXIT_ITEMS_FAILED


def test_older_schema_warns_and_checks_what_exists(tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir(mode=0o700)
    conn = sqlite3.connect(db.db_path(data))
    conn.executescript(db.MIGRATIONS[0] + "PRAGMA user_version = 1;")
    conn.close()
    report = check(data)
    assert checks(report) == {"db.schema": 1}
    assert report.exit_code(strict=False) == EXIT_OK


def test_foreign_key_violation(data: Path) -> None:
    conn = sqlite3.connect(db.db_path(data))
    conn.execute(
        "INSERT INTO files VALUES ('garmin', '999', 'summary', NULL, NULL, NULL, 'unavailable', '2026-01-01T00:00:00Z')"
    )
    conn.commit()
    conn.close()
    report = check(data)
    assert checks(report, "error") == {"db.foreign_keys": 1}


def test_not_a_database(data: Path) -> None:
    db.db_path(data).write_bytes(b"esto no es una BD" * 100)
    report = check(data)
    assert checks(report, "error") == {"db.open": 1}


# ---- locks ---------------------------------------------------------------- #


def test_held_lock_warns_without_touching_it(data: Path) -> None:
    with RunLock(data / ".lock-strava"):  # escribe su PID: la foto va después
        before = snapshot(data)
        held = verify.held_locks(data)
        report = check(data)
        after = snapshot(data)
    assert held == [data / ".lock-strava"]
    assert checks(report, "warning") == {"lock.held": 1}
    assert after == before


# ---- salida, --source y --report ------------------------------------------ #


def test_json_is_stable(data: Path) -> None:
    (data / GARMIN_DIR / "extra.fit").write_bytes(b"x")
    outs = []
    for _ in range(2):
        buf = io.StringIO()
        assert verify.run_verify(data, as_json=True, out=buf, consolidate_dir=data / "consolidate") == EXIT_OK
        doc = json.loads(buf.getvalue())
        doc.pop("checked_at")
        outs.append(doc)
    assert outs[0] == outs[1]
    doc = outs[0]
    assert doc["format"] == verify.REPORT_FORMAT
    assert doc["totals"] == {"error": 0, "warning": 1, "info": 0, "expected": 2}
    assert set(doc["findings"][0]) == {"level", "check", "source", "id", "path", "message"}
    assert [f["level"] for f in doc["findings"]] == ["warning", "expected", "expected"]


def test_source_filter(data: Path) -> None:
    (data / GARMIN_DIR / "original.fit").write_bytes(b"roto")
    report = check(data, sources=["lichess"])
    assert report.findings == []
    assert "files" not in report.checked and report.checked["games_lichess"] == 1


def test_report_file_and_refused_inside_data_dir(data: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    target = tmp_path / "informes" / "verify.json"
    assert run(data, "--report", str(target)) == EXIT_OK
    assert json.loads(target.read_text())["totals"]["error"] == 0
    assert run(data, "--report", str(data / "logs" / "verify.json")) == EXIT_USAGE
    assert "carpeta de datos" in capsys.readouterr().err
    assert not (data / "logs").exists()


def test_summary_shows_examples_and_verbose_shows_all(data: Path, capsys: pytest.CaptureFixture[str]) -> None:
    for n in range(5):
        (data / GARMIN_DIR / f"extra{n}.fit").write_bytes(b"x")
    assert run(data) == EXIT_OK
    out = capsys.readouterr().out
    assert "orphan.file: 5" in out and "… y 2 más" in out
    assert run(data, "-v") == EXIT_OK
    out = capsys.readouterr().out
    assert out.count("extra") == 5 and "activity.linked" in out


def test_held_lock_without_proc_locks(data: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Sin /proc/locks se prueba un flock compartido de solo lectura."""
    monkeypatch.setattr(verify, "_proc_locked_inodes", lambda: None)
    assert verify.held_locks(data) == []
    with RunLock(data / ".lock"):
        assert verify.held_locks(data) == [data / ".lock"]


@pytest.mark.parametrize(
    ("extra", "recorded"), [([], True), (["--full"], True), (["--quick"], False), (["--source", "garmin"], False)]
)
def test_only_a_complete_check_is_recorded(data: Path, extra: list[str], recorded: bool) -> None:
    run(data, *extra)
    assert (verify.last_verified(data) is not None) == recorded


@pytest.mark.parametrize(("mode", "warned"), [(0o700, False), (0o750, True), (0o755, True), (0o701, True)])
def test_data_folder_open_to_others_is_a_warning(data: Path, mode: int, warned: bool) -> None:
    data.chmod(mode)
    found = [f for f in verify.verify(data).findings if f.check == "data_dir.permissions"]
    assert bool(found) == warned and all(f"chmod 700 {data}" in f.message for f in found)
    assert run(data) == 0 and run(data, "--strict") == int(warned)
    assert data.stat().st_mode & 0o777 == mode  # solo avisa
