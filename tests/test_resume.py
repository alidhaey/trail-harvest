"""Idempotencia y reanudación tras fallos e interrupciones."""

from __future__ import annotations

from pathlib import Path

from trail_harvest.collectors.garmin.client import SourceError
from trail_harvest.collectors.garmin.models import Format
from trail_harvest.collectors.garmin.sync import EXIT_INTERRUPTED, EXIT_ITEMS_FAILED, EXIT_OK
from trail_harvest.common import db

from .conftest import FakeSource, ten_activities


def _rows(data_dir: Path) -> dict[str, dict]:  # type: ignore[type-arg]
    conn = db.connect(db.db_path(data_dir), readonly=True)
    out = {r["activity_id"]: dict(r) for r in conn.execute("SELECT * FROM activities")}
    conn.close()
    return out


def test_failed_activity_is_recorded_and_retried_next_run(sync, data_dir: Path) -> None:
    source = FakeSource(ten_activities()[:3])  # 110, 109, 108
    source.download_errors[("109", Format.ORIGINAL)].append(SourceError("400 Bad Request"))

    result = sync(source)

    assert result.exit_code == EXIT_ITEMS_FAILED
    assert (result.downloaded, result.failed) == (2, 1)
    rows = _rows(data_dir)
    assert rows["109"]["status"] == "error"
    assert rows["109"]["attempts"] == 1
    assert "400" in rows["109"]["error_msg"]
    assert rows["108"]["status"] == "done"  # el fallo no paró la ejecución

    source.calls.clear()
    result = sync(source)

    assert result.exit_code == EXIT_OK
    assert result.downloaded == 1
    # Solo se reintenta la que falló; nada se descarga dos veces.
    assert source.download_calls() == [("download", "109", Format.ORIGINAL)]
    rows = _rows(data_dir)
    assert rows["109"]["status"] == "done"
    assert rows["109"]["error_msg"] is None
    assert rows["109"]["attempts"] == 2


def test_ctrl_c_mid_activity_resumes_without_duplicates(sync, data_dir: Path) -> None:
    source = FakeSource(ten_activities()[:3])
    # Ctrl+C justo al pedir el GPX de la 109 (el original ya está en disco)
    source.download_errors[("109", Format.GPX)].append(KeyboardInterrupt())

    result = sync(source, formats=(Format.ORIGINAL, Format.GPX))

    assert result.exit_code == EXIT_INTERRUPTED
    assert result.stopped_reason == "interrupted"
    rows = _rows(data_dir)
    assert rows["110"]["status"] == "done"
    assert rows["109"]["status"] == "pending"  # no se marca done a medias
    assert rows["109"]["attempts"] == 0
    assert rows["108"]["status"] == "pending"
    act_dir = data_dir / "garmin/activities/2026/05/109"
    assert (act_dir / "original.zip").exists()
    assert not (act_dir / "summary.json").exists()
    assert not list(data_dir.rglob("*.tmp"))

    conn = db.connect(db.db_path(data_dir), readonly=True)
    run = conn.execute("SELECT * FROM sync_runs ORDER BY id DESC").fetchone()
    assert run["stopped_reason"] == "interrupted"
    assert run["finished_at"] is not None
    conn.close()

    source.calls.clear()
    result = sync(source, formats=(Format.ORIGINAL, Format.GPX))

    assert result.exit_code == EXIT_OK
    # El original de la 109 se reutiliza del disco: solo falta su GPX y la 108.
    assert source.download_calls() == [
        ("download", "109", Format.GPX),
        ("download", "108", Format.ORIGINAL),
        ("download", "108", Format.GPX),
    ]
    assert all(r["status"] == "done" for r in _rows(data_dir).values())


def test_rerun_after_complete_sync_downloads_nothing(sync, data_dir: Path) -> None:
    source = FakeSource(ten_activities()[:4])
    sync(source)
    source.calls.clear()

    result = sync(source)

    assert result.downloaded == 0
    assert source.download_calls() == []
    assert len(source.list_calls()) == 2  # las 4 están en la ventana de solape


def test_errors_stop_being_retried_after_max_attempts(sync, data_dir: Path) -> None:
    source = FakeSource(ten_activities()[:1])
    source.download_errors[("110", Format.ORIGINAL)].extend(SourceError("roto") for _ in range(10))

    for _ in range(4):
        sync(source, max_attempts=3)

    assert _rows(data_dir)["110"]["attempts"] == 3
    assert _rows(data_dir)["110"]["status"] == "error"
