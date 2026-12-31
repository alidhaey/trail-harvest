"""``python -m trail_harvest backup`` (F-041): instantánea de la BD y espejo de los originales."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import stat
import subprocess
from pathlib import Path

import pytest

from trail_harvest import backup, cli
from trail_harvest.common import db
from trail_harvest.common.fsutil import RunLock
from trail_harvest.common.runner import EXIT_INTERRUPTED, EXIT_ITEMS_FAILED, EXIT_LOCKED, EXIT_OK, EXIT_USAGE
from trail_harvest.config import ConfigError, parse_config

PGN = '[Event "Rated blitz game"]\n[Site "https://lichess.org/abc"]\n[Result "1-0"]\n\n1. e4 e5 1-0\n'


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def make_data_dir(tmp_path: Path) -> Path:
    """Carpeta de datos sintética: una actividad de Garmin con su original, una
    exclusiva de Strava, una partida con su fichero mensual, un log y lo que
    no se respalda (consolidate/, .bak, locks)."""
    data = tmp_path / "data"
    files = {
        "garmin/2024/05/111/original.fit": b"FIT" + bytes(range(256)) * 10,
        "garmin/2024/05/111/summary.json": b'{"activityId": 111}\n',
        "strava/2018/05/222/activity.json": b'{"id": 222}\n',
        "strava/2018/05/222/streams.json": b'{"time": [0, 1]}\n',
        "chess/lichess/yo/2026/03.ndjson": b'{"id": "abc"}\n',
        "logs/garmin-2026-12-23.log": b"log\n",
    }
    for rel, content in files.items():
        (data / rel).parent.mkdir(parents=True, exist_ok=True)
        (data / rel).write_bytes(content)
    (data / "consolidate").mkdir()
    (data / "consolidate" / "chess.pgn").write_text(PGN)
    (data / "trail-harvest.db.bak-old").write_bytes(b"copia manual")
    (data / ".lock").write_text("1\n")

    conn = db.connect(db.db_path(data))
    db.migrate(conn)
    with conn:
        db.insert_pending(
            conn,
            [
                db.ActivityRecord("garmin", "111", "2024-05-01T08:00:00Z", "2024-05-01T10:00:00", "running", "r", 1.0, 60.0, {}),
                db.ActivityRecord("strava", "222", "2018-05-01T08:00:00Z", "2018-05-01T10:00:00", "Ride", "s", 1.0, 60.0, {}),
            ],
            status="done",
        )
        db.insert_chess_games(
            conn,
            [
                db.ChessGameRecord(
                    source="lichess", game_id="abc", account="yo", played_at_utc="2026-03-05T20:15:00Z",
                    white="yo", black="rival", my_color="white", result="1-0", my_result="win",
                    speed="blitz", time_control="300", rated=True, variant="standard", eco=None,
                    opening=None, my_rating=None, opp_rating=None, url=None, pgn=PGN, raw={"id": "abc"},
                    raw_path="chess/lichess/yo/2026/03.ndjson",
                )  # fmt: skip
            ],
        )
    for source, aid, rels in (
        ("garmin", "111", [("original_fit", "garmin/2024/05/111/original.fit"), ("summary", "garmin/2024/05/111/summary.json")]),
        ("strava", "222", [("detail", "strava/2018/05/222/activity.json"), ("streams", "strava/2018/05/222/streams.json")]),
    ):
        db.add_files(
            conn,
            source,
            aid,
            [db.FileRecord(fmt, rel, len(files[rel]), sha(files[rel]), "done") for fmt, rel in rels],
        )
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.close()
    for suffix in ("-wal", "-shm"):
        Path(f"{db.db_path(data)}{suffix}").unlink(missing_ok=True)
    return data


def run(data: Path, *extra: str, output: Path | None = None) -> int:
    argv = ["backup", "--data-dir", str(data), "--config", str(data.parent / "no-config.toml")]
    (data.parent / "no-config.toml").write_text("", encoding="utf-8")
    if output is not None:
        argv += ["--output", str(output)]
    return cli.main([*argv, *extra])


def tree(root: Path, *, skip: tuple[str, ...] = ()) -> dict[str, bytes]:
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file() and not p.relative_to(root).as_posix().startswith(skip)
    }


def snapshots(out: Path) -> list[Path]:
    root = out / backup.SNAPSHOTS
    return sorted(p for p in root.iterdir() if not p.name.startswith(".")) if root.is_dir() else []


def manifest(snapshot: Path) -> dict:
    return json.loads((snapshot / backup.MANIFEST_FILENAME).read_text())


@pytest.fixture
def data(tmp_path: Path) -> Path:
    return make_data_dir(tmp_path)


# ---- copia completa ------------------------------------------------------- #


def test_backup_snapshot_and_mirror(data: Path, tmp_path: Path) -> None:
    secret = Path.home() / ".config" / "trail-harvest" / "lichess-token"  # HOME temporal (conftest)
    secret.parent.mkdir(parents=True)
    secret.write_text("lip_secreto\n")
    before = tree(data, skip=("logs/",))
    out = tmp_path / "backup"

    assert run(data, output=out) == EXIT_OK

    assert tree(data, skip=("logs/",)) == before  # no toca los datos (solo su log)
    [snap] = snapshots(out)
    m = manifest(snap)
    assert m["database"]["schema_version"] == db.SCHEMA_VERSION
    assert m["database"]["counts"]["activities"] == {"garmin": 1, "strava": 1}
    assert m["database"]["counts"]["chess_games"] == {"lichess": 1}
    assert m["files"]["copied"] >= 6 and m["files"]["unchanged"] == 0  # + el log del propio backup
    assert set(m["excluded"]) == {"consolidate", "trail-harvest.db.bak-old", ".lock"}
    mirror = out / backup.FILES
    originals = {k: v for k, v in tree(data, skip=("logs/",)).items() if k.split("/")[0] in backup.MIRROR_DIRS}
    assert tree(mirror, skip=(backup.SUMS_FILENAME, "logs/")) == originals
    assert (mirror / "logs" / "garmin-2026-12-23.log").read_bytes() == b"log\n"
    assert not (mirror / "consolidate").exists()
    # Verificable sin trail-harvest
    for where in (snap, mirror):
        subprocess.run(["sha256sum", "--quiet", "-c", backup.SUMS_FILENAME], cwd=where, check=True)
    # La copia de la BD es autónoma y válida
    copy = sqlite3.connect(snap / db.DB_FILENAME)
    assert copy.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
    assert copy.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    copy.close()
    # Permisos restrictivos y ningún secreto
    assert stat.S_IMODE((snap / db.DB_FILENAME).stat().st_mode) == 0o600
    assert stat.S_IMODE(snap.stat().st_mode) == 0o700
    assert all(b"lip_secreto" not in content for content in tree(out).values())


def test_second_run_copies_nothing(data: Path, tmp_path: Path) -> None:
    out = tmp_path / "backup"
    assert run(data, output=out) == EXIT_OK
    mtimes = {p: p.stat().st_mtime_ns for p in (out / backup.FILES / "garmin").rglob("*") if p.is_file()}
    assert run(data, output=out) == EXIT_OK
    second = manifest(snapshots(out)[-1])
    assert len(snapshots(out)) == 2
    assert all(r.startswith("logs/") for r in second["files"]["replaced"])
    assert not (out / backup.VERSIONS).exists()  # los logs no guardan versiones
    assert {p: p.stat().st_mtime_ns for p in mtimes} == mtimes


def test_changed_file_keeps_previous_version(data: Path, tmp_path: Path) -> None:
    out = tmp_path / "backup"
    assert run(data, output=out) == EXIT_OK
    month = "chess/lichess/yo/2026/03.ndjson"
    old = (data / month).read_bytes()
    (data / month).write_bytes(old + b'{"id": "def"}\n')

    assert run(data, output=out) == EXIT_OK

    snap = snapshots(out)[-1]
    assert month in manifest(snap)["files"]["replaced"]
    assert (out / backup.FILES / month).read_bytes() == (data / month).read_bytes()
    assert (out / backup.VERSIONS / snap.name / month).read_bytes() == old


def test_corrupt_original_never_overwrites_the_good_copy(
    data: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "backup"
    assert run(data, output=out) == EXIT_OK
    fit = "garmin/2024/05/111/original.fit"
    good = (data / fit).read_bytes()
    (data / fit).write_bytes(b"\x00" * len(good))  # corrupción silenciosa en los datos
    capsys.readouterr()

    assert run(data, output=out) == EXIT_ITEMS_FAILED

    assert (out / backup.FILES / fit).read_bytes() == good
    snap = snapshots(out)[-1]
    assert manifest(snap)["files"]["corrupt"] == [fit]
    assert "posible corrupción" in capsys.readouterr().out
    subprocess.run(["sha256sum", "--quiet", "-c", backup.SUMS_FILENAME], cwd=out / backup.FILES, check=True)


def test_removed_file_is_retained(data: Path, tmp_path: Path) -> None:
    out = tmp_path / "backup"
    assert run(data, output=out) == EXIT_OK
    gone = "logs/garmin-2026-12-23.log"  # la BD no lo cita: no es un problema
    (data / gone).unlink()
    assert run(data, output=out) == EXIT_OK
    assert (out / backup.FILES / gone).exists()
    assert gone in manifest(snapshots(out)[-1])["files"]["retained_not_in_data"]


@pytest.mark.parametrize("gone", ["strava/2018/05/222/streams.json", "chess/lichess/yo/2026/03.ndjson"])
def test_missing_cited_file_is_reported(
    data: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], gone: str
) -> None:
    """B-016: con y sin copia anterior, también en dry-run; la instantánea se crea igual."""
    old, new = tmp_path / "con-copia", tmp_path / "nueva"
    assert run(data, output=old) == EXIT_OK
    (data / gone).unlink()
    capsys.readouterr()

    assert run(data, "--dry-run", output=old) == EXIT_ITEMS_FAILED
    assert run(data, output=old) == EXIT_ITEMS_FAILED
    assert f"{gone}: la BD lo da por guardado" in (text := capsys.readouterr().out) and "recupéralo de ella" in text
    assert (old / backup.FILES / gone).exists()
    assert manifest(snapshots(old)[-1])["files"]["missing"] == [gone]

    assert run(data, output=new) == EXIT_ITEMS_FAILED
    assert "tampoco está en la copia" in capsys.readouterr().out
    assert len(snapshots(new)) == 1


def test_unreadable_original_does_not_stop_the_rest(
    data: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """B-019: se informa y se copia lo demás; el espejo conserva lo que tenía."""
    out = tmp_path / "backup"
    assert run(data, output=out) == EXIT_OK
    fit, month = "garmin/2024/05/111/original.fit", "chess/lichess/yo/2026/03.ndjson"
    good = (data / fit).read_bytes()
    (data / month).write_bytes((data / month).read_bytes() + b'{"id": "def"}\n')
    (data / fit).chmod(0)
    capsys.readouterr()

    assert run(data, "--dry-run", output=out) == EXIT_ITEMS_FAILED
    assert run(data, output=out) == EXIT_ITEMS_FAILED
    (data / fit).chmod(0o600)

    assert f"{fit}: no se puede leer" in capsys.readouterr().out
    assert (out / backup.FILES / fit).read_bytes() == good
    assert (out / backup.FILES / month).read_bytes() == (data / month).read_bytes()
    last = manifest(snapshots(out)[-1])
    assert last["files"]["unreadable"] == [fit] and last["files"]["missing"] == []
    subprocess.run(["sha256sum", "--quiet", "-c", backup.SUMS_FILENAME], cwd=out / backup.FILES, check=True)


def test_disk_full_replacing_a_file_keeps_the_mirror_whole(
    data: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """B-020: la versión anterior sigue en el espejo si la nueva no se puede escribir."""
    out = tmp_path / "backup"
    assert run(data, output=out) == EXIT_OK
    month = "chess/lichess/yo/2026/03.ndjson"
    old = (data / month).read_bytes()
    (data / month).write_bytes(old + b'{"id": "def"}\n')
    real = backup.atomic_write_bytes

    def full(path: Path, payload: bytes, **kw: object) -> None:
        if path == out / backup.FILES / month:
            raise OSError(28, "No space left on device")
        real(path, payload, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(backup, "atomic_write_bytes", full)
    assert run(data, output=out) == EXIT_ITEMS_FAILED
    assert (out / backup.FILES / month).read_bytes() == old
    assert len(snapshots(out)) == 1

    monkeypatch.setattr(backup, "atomic_write_bytes", real)
    assert run(data, output=out) == EXIT_OK
    snap = snapshots(out)[-1]
    assert (out / backup.VERSIONS / snap.name / month).read_bytes() == old
    subprocess.run(["sha256sum", "--quiet", "-c", backup.SUMS_FILENAME], cwd=out / backup.FILES, check=True)


def test_file_added_during_the_backup_is_not_cited(
    data: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """B-015: una sync que registra un fichero justo antes o después de copiar la BD."""
    real = backup.snapshot_db

    def sync_writes(name: str) -> None:
        rel = f"garmin/2024/05/111/{name}"
        (data / rel).write_bytes(b"gpx")
        conn = db.connect(db.db_path(data))
        db.add_files(conn, "garmin", "111", [db.FileRecord(name, rel, 3, sha(b"gpx"), "done")])
        conn.close()

    def snapshot(source: Path, target: Path) -> None:
        sync_writes("antes.gpx")
        real(source, target)
        sync_writes("despues.gpx")

    monkeypatch.setattr(backup, "snapshot_db", snapshot)
    out = tmp_path / "backup"
    assert run(data, output=out) == EXIT_OK
    conn = sqlite3.connect(snapshots(out)[0] / db.DB_FILENAME)
    cited = backup.cited_files(conn)
    conn.close()
    assert "garmin/2024/05/111/antes.gpx" in cited and "garmin/2024/05/111/despues.gpx" not in cited
    assert all((out / backup.FILES / rel).is_file() for rel in cited)


# ---- destino ----------------------------------------------------------------- #


def test_destination_is_required(data: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(data) == EXIT_USAGE
    assert "falta el destino" in capsys.readouterr().out


@pytest.mark.parametrize("inside", [".", "garmin/backup", "copias"])
def test_destination_inside_data_dir_is_refused(data: Path, inside: str) -> None:
    assert run(data, output=data / inside) == EXIT_USAGE
    assert not (data / "copias").exists()


def test_backup_dir_from_config(data: Path, tmp_path: Path) -> None:
    out = tmp_path / "desde-config"
    config = tmp_path / "config.toml"
    config.write_text(f'backup_dir = "{out}"\n', encoding="utf-8")
    assert cli.main(["backup", "--data-dir", str(data), "--config", str(config)]) == EXIT_OK
    assert len(snapshots(out)) == 1


def test_config_backup_dir_must_be_absolute() -> None:
    assert parse_config({"backup_dir": "/media/usb/copia"}).backup_dir == Path("/media/usb/copia")
    with pytest.raises(ConfigError, match="absoluta"):
        parse_config({"backup_dir": "copia"})
    with pytest.raises(ConfigError, match="arriba del todo"):
        parse_config({"garmin": {"backup_dir": "/x"}})


@pytest.mark.parametrize(
    ("disks", "text"),
    [
        ((["nvme0n1"], ["nvme0n1"]), "MISMO disco"),
        ((["nvme0n1"], ["sdb"]), "otro disco"),
        ((["nvme0n1"], None), "no se ha podido saber"),
    ],
)
def test_disk_warning(
    data: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    disks: tuple[list[str] | None, list[str] | None],
    text: str,
) -> None:
    by_path = {data: disks[0], tmp_path / "backup": disks[1]}
    monkeypatch.setattr(backup, "physical_disks", lambda p: set(by_path[p]) if by_path.get(p) else None)
    assert run(data, "--dry-run", output=tmp_path / "backup") == EXIT_OK
    assert text in capsys.readouterr().out


def test_physical_disks_unknown_for_virtual_filesystems() -> None:
    assert backup.physical_disks(Path("/proc")) is None


# ---- dry-run, lock, cortes y espacio ---------------------------------------- #


def test_dry_run_writes_nothing(data: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    before = tree(data)
    out = tmp_path / "backup"
    assert run(data, "--dry-run", output=out) == EXIT_OK
    assert not out.exists()
    assert tree(data) == before
    assert not list((data / "logs").glob("backup-*"))
    assert "6 nuevos" in capsys.readouterr().out


def test_lock_on_the_destination(data: Path, tmp_path: Path) -> None:
    out = tmp_path / "backup"
    out.mkdir()
    with RunLock(out / backup.LOCK_FILENAME):
        assert run(data, output=out) == EXIT_LOCKED
    assert snapshots(out) == []


def _no_partial_snapshot(out: Path) -> None:
    assert snapshots(out) == []
    assert not any((out / backup.SNAPSHOTS).glob(".tmp-*"))


def test_interrupted_backup_leaves_no_snapshot(data: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real = backup.atomic_write_bytes

    def interrupt_on_manifest(path: Path, payload: bytes, **kw: object) -> None:
        if path.name == backup.MANIFEST_FILENAME:
            raise KeyboardInterrupt
        real(path, payload, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(backup, "atomic_write_bytes", interrupt_on_manifest)
    out = tmp_path / "backup"
    assert run(data, output=out) == EXIT_INTERRUPTED
    _no_partial_snapshot(out)
    # El espejo ya copiado es válido y la siguiente ejecución lo completa
    monkeypatch.setattr(backup, "atomic_write_bytes", real)
    assert run(data, output=out) == EXIT_OK
    assert len(snapshots(out)) == 1


def test_not_enough_space_does_not_start(data: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(backup, "_free_bytes", lambda p: 1000)
    out = tmp_path / "backup"
    assert run(data, output=out) == EXIT_ITEMS_FAILED
    _no_partial_snapshot(out)
    assert not (out / backup.FILES).exists()


def test_disk_full_while_writing_cleans_up(data: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def full(source: Path, target: Path) -> None:
        target.write_bytes(b"a medias")
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(backup, "snapshot_db", full)
    out = tmp_path / "backup"
    assert run(data, output=out) == EXIT_ITEMS_FAILED
    _no_partial_snapshot(out)


def test_db_changing_during_the_copy_is_copied_again_with_locks(
    data: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = backup._copy_db
    uris: list[str] = []

    def copy_then_sync_writes(uri: str, target: Path) -> None:
        real(uri, target)
        uris.append(uri)
        if len(uris) == 1:  # una sync empieza justo después de la primera copia
            conn = db.connect(db.db_path(data))
            with conn:
                db.set_state(conn, "garmin", "x", "1")
            conn.close()

    monkeypatch.setattr(backup, "_copy_db", copy_then_sync_writes)
    out = tmp_path / "backup"
    assert run(data, output=out) == EXIT_OK
    assert ["immutable=1" in u for u in uris] == [True, False]
    assert manifest(snapshots(out)[0])["database"]["counts"]["sync_state"] == {"garmin": 1}


def test_snapshot_is_consistent_with_an_active_writer(data: Path, tmp_path: Path) -> None:
    writer = db.connect(db.db_path(data))
    writer.execute("BEGIN IMMEDIATE")
    writer.execute(
        "INSERT INTO sync_state (source, key, value, updated_at) VALUES ('garmin', 'x', '1', '2026-12-23T00:00:00Z')"
    )
    try:
        out = tmp_path / "backup"
        assert run(data, output=out) == EXIT_OK
    finally:
        writer.commit()
        writer.close()
    [snap] = snapshots(out)
    assert "sync_state" not in manifest(snap)["database"]["counts"] or manifest(snap)["database"]["counts"][
        "sync_state"
    ].get("garmin", 0) == 0


# ---- restauración (solo en directorios temporales) -------------------------- #


def test_restore_into_a_temporary_dir(data: Path, tmp_path: Path) -> None:
    out = tmp_path / "backup"
    assert run(data, output=out) == EXIT_OK
    [snap] = snapshots(out)

    restored = tmp_path / "restaurado"
    shutil.copytree(out / backup.FILES, restored, ignore=shutil.ignore_patterns(backup.SUMS_FILENAME))
    shutil.copy2(snap / db.DB_FILENAME, db.db_path(restored))

    conn = db.connect(db.db_path(restored), readonly=True)
    rows = conn.execute("SELECT rel_path, size_bytes, sha256 FROM files WHERE status = 'done'").fetchall()
    conn.close()
    assert rows
    for rel, size, digest in rows:
        content = (restored / rel).read_bytes()
        assert (len(content), sha(content)) == (size, digest)
    config = tmp_path / "vacio.toml"
    config.write_text("")
    assert cli.main(["consolidate", "--data-dir", str(restored), "--config", str(config)]) == EXIT_OK
    assert "PlatformGameId" in (restored / "consolidate" / "chess.pgn").read_text()
    assert os.path.samefile(restored, restored)  # nada fuera del temporal
