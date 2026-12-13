"""F-020: ``extract-originals``, reproceso local de los zips ya descargados."""

from __future__ import annotations

from pathlib import Path

import pytest

from trail_harvest.collectors.garmin import cli
from trail_harvest.collectors.garmin.extract import candidates, run_extract
from trail_harvest.common import db
from trail_harvest.common.fsutil import AlreadyRunningError, RunLock

from .conftest import FakeSource, fit_bytes, gpx_bytes, make_activity, zip_of

GPX_ID, FIT_ID, MULTI_ID = "7258", "900", "901"


def _dir(data_dir: Path, activity_id: str) -> Path:
    month = {"7258": "2016/05", "900": "2026/01", "901": "2016/06", "7300": "2016/07"}[activity_id]
    return data_dir / "garmin/activities" / month / activity_id


def _files(data_dir: Path, activity_id: str) -> dict[str, dict]:  # type: ignore[type-arg]
    conn = db.connect(db.db_path(data_dir), readonly=True)
    rows = conn.execute("SELECT * FROM files WHERE activity_id = ?", (activity_id,))
    out = {r["format"]: dict(r) for r in rows}
    conn.close()
    return out


def _activity(data_dir: Path, activity_id: str) -> dict:  # type: ignore[type-arg]
    conn = db.connect(db.db_path(data_dir), readonly=True)
    row = dict(conn.execute("SELECT * FROM activities WHERE activity_id = ?", (activity_id,)).fetchone())
    conn.close()
    return row


def _snapshot(data_dir: Path) -> dict[str, bytes]:
    return {str(p.relative_to(data_dir)): p.read_bytes() for p in sorted(data_dir.rglob("*")) if p.is_file()}


def _forget_original(data_dir: Path, activity_id: str, kind: str = "original_gpx") -> None:
    """Deja la actividad como la dejaba el código anterior a F-020: solo el zip."""
    name = kind.replace("original_", "original.")
    (_dir(data_dir, activity_id) / name).unlink()
    conn = db.connect(db.db_path(data_dir))
    with conn:
        conn.execute("DELETE FROM files WHERE activity_id = ? AND format = ?", (activity_id, kind))
    conn.close()


@pytest.fixture
def legacy(sync, data_dir: Path) -> Path:
    """Tres actividades descargadas: GPX de Runtastic sin extraer, FIT normal y zip múltiple."""
    source = FakeSource(
        [
            make_activity(int(FIT_ID), "2026-01-10"),
            make_activity(int(MULTI_ID), "2016-06-02", type_key="cycling"),
            make_activity(int(GPX_ID), "2016-05-01", type_key="cycling"),
        ]
    )
    source.originals[GPX_ID] = zip_of({f"{GPX_ID}_ACTIVITY.gpx": gpx_bytes(GPX_ID)})
    source.originals[MULTI_ID] = zip_of({"a.gpx": gpx_bytes("a"), "b.gpx": gpx_bytes("b")})
    assert sync(source).downloaded == 3
    _forget_original(data_dir, GPX_ID)
    return data_dir


def test_candidates_are_zips_without_extracted_original(legacy: Path) -> None:
    conn = db.connect(db.db_path(legacy), readonly=True)
    ids = [r["activity_id"] for r in candidates(conn)]
    conn.close()
    assert ids == [GPX_ID, MULTI_ID]  # la del FIT ya tiene original_fit


def test_extracts_gpx_and_registers_it_without_touching_the_rest(legacy: Path) -> None:
    before_files = _files(legacy, GPX_ID)
    before_act = _activity(legacy, GPX_ID)

    result = run_extract(legacy)

    assert result.checked == 2
    assert dict(result.extracted) == {"original_gpx": 1}
    assert result.skipped == 1 and result.failed == 0 and result.exit_code == 0
    act_dir = _dir(legacy, GPX_ID)
    assert (act_dir / "original.gpx").read_bytes() == gpx_bytes(GPX_ID)
    files = _files(legacy, GPX_ID)
    assert files["original_gpx"]["rel_path"] == "garmin/activities/2016/05/7258/original.gpx"
    assert files["original_gpx"]["size_bytes"] == len(gpx_bytes(GPX_ID))
    assert files["original_gpx"]["status"] == "done"
    # Lo demás, intacto: filas de files, estado, intentos y fechas de la actividad
    assert {k: v for k, v in files.items() if k != "original_gpx"} == before_files
    assert _activity(legacy, GPX_ID) == before_act
    # El zip múltiple sigue solo como zip
    assert sorted(p.name for p in _dir(legacy, MULTI_ID).iterdir()) == ["original.zip", "summary.json"]


def test_second_run_changes_nothing(legacy: Path) -> None:
    run_extract(legacy)
    snapshot = _snapshot(legacy)
    files = _files(legacy, GPX_ID)

    result = run_extract(legacy)

    assert result.extracted == {} and result.failed == 0
    assert result.checked == 1  # solo queda el zip múltiple, que se vuelve a saltar
    assert _files(legacy, GPX_ID) == files
    after = _snapshot(legacy)
    # La BD puede cambiar de bytes (WAL), los ficheros de actividades no
    assert {k: v for k, v in after.items() if k.startswith("garmin/")} == {
        k: v for k, v in snapshot.items() if k.startswith("garmin/")
    }


def test_dry_run_writes_nothing(legacy: Path) -> None:
    # Sin -wal, como tras cerrar el último sync
    for p in legacy.glob("trail-harvest.db-*"):
        p.unlink()
    snapshot = _snapshot(legacy)

    result = run_extract(legacy, dry_run=True)

    assert dict(result.extracted) == {"original_gpx": 1} and result.skipped == 1
    assert _snapshot(legacy) == snapshot
    assert not (_dir(legacy, GPX_ID) / "original.gpx").exists()


def test_resumes_after_cut_between_write_and_register(legacy: Path) -> None:
    """Si se cortó tras escribir el fichero y antes de registrarlo, se registra el mismo."""
    path = _dir(legacy, GPX_ID) / "original.gpx"
    path.write_bytes(gpx_bytes(GPX_ID))
    mtime = path.stat().st_mtime_ns

    run_extract(legacy)

    assert path.stat().st_mtime_ns == mtime  # reutilizado, no reescrito
    assert _files(legacy, GPX_ID)["original_gpx"]["status"] == "done"


def test_stale_partial_file_is_replaced(legacy: Path) -> None:
    path = _dir(legacy, GPX_ID) / "original.gpx"
    path.write_bytes(b"<gpx a medias")

    run_extract(legacy)

    assert path.read_bytes() == gpx_bytes(GPX_ID)


def test_missing_or_altered_zip_fails_and_continues(sync, data_dir: Path) -> None:
    source = FakeSource(
        [make_activity(7300, "2016-07-01"), make_activity(int(GPX_ID), "2016-05-01")]
    )
    for i in ("7300", GPX_ID):
        source.originals[i] = zip_of({f"{i}_ACTIVITY.gpx": gpx_bytes(i)})
    sync(source)
    _forget_original(data_dir, "7300")
    _forget_original(data_dir, GPX_ID)
    (_dir(data_dir, "7300") / "original.zip").write_bytes(zip_of({"x.gpx": b"otro"}))

    result = run_extract(data_dir)

    assert result.failed == 1 and result.exit_code == 1
    assert dict(result.extracted) == {"original_gpx": 1}
    assert not (_dir(data_dir, "7300") / "original.gpx").exists()
    assert "original_gpx" not in _files(data_dir, "7300")

    (_dir(data_dir, "7300") / "original.zip").unlink()
    assert run_extract(data_dir).failed == 1


def test_also_extracts_a_missing_fit(sync, data_dir: Path) -> None:
    """Un zip con un FIT sin ``original_fit`` registrado también se repara."""
    sync(FakeSource([make_activity(int(FIT_ID), "2026-01-10")]))
    _forget_original(data_dir, FIT_ID, "original_fit")

    result = run_extract(data_dir)

    assert dict(result.extracted) == {"original_fit": 1}
    assert (_dir(data_dir, FIT_ID) / "original.fit").read_bytes() == fit_bytes(FIT_ID)


def test_only_garmin_done_activities(legacy: Path) -> None:
    conn = db.connect(db.db_path(legacy))
    with conn:
        conn.execute("UPDATE activities SET status = 'error' WHERE activity_id = ?", (GPX_ID,))
    conn.close()
    assert run_extract(legacy).checked == 1


def test_takes_the_garmin_lock(legacy: Path) -> None:
    with RunLock(legacy / ".lock"), pytest.raises(AlreadyRunningError):
        run_extract(legacy)


# --- CLI -------------------------------------------------------------------- #


def test_cli_extracts_and_logs(legacy: Path) -> None:
    assert cli.main(["extract-originals", "--data-dir", str(legacy)]) == 0
    assert (_dir(legacy, GPX_ID) / "original.gpx").exists()
    logs = list((legacy / "logs").glob("garmin-*.log"))
    assert logs and "original.gpx" in logs[0].read_text()


def test_cli_exit_codes(legacy: Path, tmp_path: Path) -> None:
    assert cli.main(["extract-originals", "--data-dir", str(tmp_path / "vacía")]) == 2
    assert not (tmp_path / "vacía").exists()
    with RunLock(legacy / ".lock"):
        assert cli.main(["extract-originals", "--data-dir", str(legacy)]) == 4
    assert cli.main(["extract-originals", "--data-dir", str(legacy), "--dry-run"]) == 0
    assert not (_dir(legacy, GPX_ID) / "original.gpx").exists()
