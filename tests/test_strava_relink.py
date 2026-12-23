"""F-025: ``strava relink``, enlazar con Garmin exclusivas ya descargadas."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest

from trail_harvest.collectors.strava import cli
from trail_harvest.collectors.strava.relink import candidates, run_relink
from trail_harvest.common import db
from trail_harvest.common.fsutil import AlreadyRunningError, RunLock

from .strava_fakes import FakeStrava, add_garmin, run_strava, strava_activity


def _rows(data_dir: Path, sql: str, *params: object) -> list[sqlite3.Row]:
    conn = db.connect(db.db_path(data_dir), readonly=True)
    rows = list(conn.execute(sql, params))
    conn.close()
    return rows


def _links(data_dir: Path) -> dict[str, tuple[str, str]]:
    rows = _rows(data_dir, "SELECT activity_id, linked_activity_id, method FROM activity_links")
    return {r[0]: (r[1], r[2]) for r in rows}


def _snapshot(data_dir: Path) -> dict[str, bytes]:
    return {str(p.relative_to(data_dir)): p.read_bytes() for p in sorted(data_dir.rglob("*")) if p.is_file()}


class GarminDeviceStrava(FakeStrava):
    """El detalle dice que se grabó con un Garmin (el resumen del listado no lo dice)."""

    def get_activity(self, activity_id: str) -> dict[str, Any]:
        detail = super().get_activity(activity_id)
        detail["device_name"] = "Garmin fēnix 5S"
        return detail


@pytest.fixture
def downloaded(data_dir: Path) -> Path:
    """Tres exclusivas descargadas; después Garmin trae dos de ellas."""
    activities = [
        strava_activity(703, "2018-05-03T08:00:00Z"),  # Garmin la trae después, mismo segundo
        strava_activity(702, "2018-05-02T08:00:30Z", elapsed=3650),  # ±60 s y misma duración
        strava_activity(701, "2018-05-01T08:00:00Z"),  # sigue exclusiva
    ]
    assert run_strava(data_dir, FakeStrava(activities)).downloaded == 3
    add_garmin(data_dir, "9703", "2018-05-03T08:00:00Z", duration_s=1200)
    add_garmin(data_dir, "9702", "2018-05-02T08:00:00Z", duration_s=3600)
    return data_dir


def test_links_downloaded_exclusives_and_keeps_their_files(downloaded: Path) -> None:
    before = {r["activity_id"]: dict(r) for r in _rows(downloaded, "SELECT * FROM activities WHERE source='strava'")}
    files_before = _rows(downloaded, "SELECT * FROM files WHERE source='strava' ORDER BY activity_id, format")
    disk_before = _snapshot(downloaded / "strava")

    result = run_relink(downloaded)

    assert result.checked == 3 and result.failed == 0 and result.exit_code == 0
    assert _links(downloaded) == {"703": ("9703", "start_time"), "702": ("9702", "start_time")}
    # Ficheros, local_path, estado e intentos: intactos
    after = {r["activity_id"]: dict(r) for r in _rows(downloaded, "SELECT * FROM activities WHERE source='strava'")}
    assert after == before
    assert after["703"]["local_path"] == "strava/activities/2018/05/703"
    assert [dict(r) for r in _rows(downloaded, "SELECT * FROM files WHERE source='strava' ORDER BY activity_id, format")] == [
        dict(r) for r in files_before
    ]
    assert _snapshot(downloaded / "strava") == disk_before


def test_second_run_changes_nothing(downloaded: Path) -> None:
    run_relink(downloaded)
    links = _rows(downloaded, "SELECT * FROM activity_links")

    result = run_relink(downloaded)

    assert result.checked == 1 and result.links == []  # solo la que sigue exclusiva
    assert [dict(r) for r in _rows(downloaded, "SELECT * FROM activity_links")] == [dict(r) for r in links]


def test_dry_run_writes_nothing(downloaded: Path) -> None:
    for p in downloaded.glob("trail-harvest.db-*"):
        p.unlink()
    snapshot = _snapshot(downloaded)

    result = run_relink(downloaded, dry_run=True)

    assert {(link.activity_id, link.garmin_id) for link in result.links} == {("703", "9703"), ("702", "9702")}
    assert _snapshot(downloaded) == snapshot
    assert _links(downloaded) == {}


def test_uses_saved_detail_device_to_widen_the_window(data_dir: Path) -> None:
    """Grabada con un Garmin (lo dice el detalle): ±15 min sin mirar la duración, como al listar."""
    swim = strava_activity(801, "2022-11-22T20:02:12Z", elapsed=2953)
    run_strava(data_dir, GarminDeviceStrava([swim]))
    add_garmin(data_dir, "10020808461", "2022-11-22T19:59:58Z", duration_s=975.9)

    assert run_relink(data_dir).links[0].garmin_id == "10020808461"


def test_without_garmin_device_the_strict_rule_applies(data_dir: Path) -> None:
    other = strava_activity(802, "2022-11-22T20:02:12Z", elapsed=2953)  # detalle: Polar
    run_strava(data_dir, FakeStrava([other]))
    add_garmin(data_dir, "10020808461", "2022-11-22T19:59:58Z", duration_s=975.9)

    assert run_relink(data_dir).links == []


def test_unreadable_detail_falls_back_to_summary(downloaded: Path) -> None:
    (downloaded / "strava/activities/2018/05/703/activity.json").write_text("{roto")
    assert "703" in {link.activity_id for link in run_relink(downloaded).links}


def test_external_id_link(data_dir: Path) -> None:
    """Caso real: tramos de una multideporte descargados antes de que existiera la regla."""
    ext = "garmin_push_3866640603-3866640556"
    run_strava(data_dir, FakeStrava([strava_activity(602, "2019-07-21T08:41:23Z", external_id=ext)]))
    assert _links(data_dir) == {}  # Garmin aún no estaba
    add_garmin(data_dir, "3866640556", "2019-07-21T06:50:08Z")

    run_relink(data_dir)

    assert _links(data_dir) == {"602": ("3866640556", "external_id")}


def test_only_downloaded_unlinked_strava_activities(downloaded: Path) -> None:
    conn = db.connect(db.db_path(downloaded))
    with conn:
        conn.execute("UPDATE activities SET status = 'error' WHERE activity_id = '701'")
        db.add_link(conn, "strava", "702", "garmin", "9702", "manual")
    ids = [r["activity_id"] for r in candidates(conn)]
    conn.close()
    assert ids == ["703"]


def test_takes_the_strava_lock_not_garmin(downloaded: Path) -> None:
    with RunLock(downloaded / ".lock-strava"), pytest.raises(AlreadyRunningError):
        run_relink(downloaded)
    with RunLock(downloaded / ".lock"):  # un sync de Garmin a la vez no molesta
        assert len(run_relink(downloaded).links) == 2


# --- CLI -------------------------------------------------------------------- #


def test_cli_links_and_logs(downloaded: Path) -> None:
    assert cli.main(["relink", "--data-dir", str(downloaded)]) == 0
    assert set(_links(downloaded)) == {"702", "703"}
    logs = list((downloaded / "logs").glob("strava-*.log"))
    assert logs and "9703" in logs[0].read_text()


def test_cli_exit_codes(downloaded: Path, tmp_path: Path) -> None:
    assert cli.main(["relink", "--data-dir", str(tmp_path / "vacía")]) == 2
    assert not (tmp_path / "vacía").exists()
    with RunLock(downloaded / ".lock-strava"):
        assert cli.main(["relink", "--data-dir", str(downloaded)]) == 4
    assert cli.main(["relink", "--data-dir", str(downloaded), "--dry-run"]) == 0
    assert _links(downloaded) == {}


def test_links_once_the_garmin_original_arrives(downloaded: Path) -> None:
    """B-009: lo que se descargó porque Garmin aún no tenía el original se enlaza después."""
    conn = db.connect(db.db_path(downloaded))
    with conn:
        conn.execute("DELETE FROM files WHERE source = 'garmin' AND format LIKE 'original%'")
    conn.close()
    assert run_relink(downloaded).links == []

    add_garmin(downloaded, "9703", "2018-05-03T08:00:00Z", duration_s=1200)  # ya existe: solo ficheros
    add_garmin(downloaded, "9702", "2018-05-02T08:00:00Z", duration_s=3600)
    assert {link.garmin_id for link in run_relink(downloaded).links} == {"9703", "9702"}
