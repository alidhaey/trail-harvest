"""Sync de Strava: listado, duplicados de Garmin, descarga, reanudación y límites."""

from __future__ import annotations

import json
import sqlite3
from datetime import date
from pathlib import Path

from trail_harvest.collectors.strava.client import AuthRequiredError, DailyLimitError, RateLimitedError
from trail_harvest.collectors.strava.models import Format
from trail_harvest.collectors.strava.sync import (
    EXIT_AUTH,
    EXIT_OK,
    EXIT_TEMPFAIL,
    STATE_BACKFILL_BEFORE,
    STATE_BACKFILL_COMPLETE,
)
from trail_harvest.common import db

from .strava_fakes import FakeStrava, add_garmin, run_strava, six_activities, strava_activity


def _rows(data_dir: Path, sql: str, *params: object) -> list[sqlite3.Row]:
    conn = db.connect(db.db_path(data_dir), readonly=True)
    rows = list(conn.execute(sql, params))
    conn.close()
    return rows


def _state(data_dir: Path, key: str) -> str | None:
    conn = db.connect(db.db_path(data_dir), readonly=True)
    value = db.get_state(conn, "strava", key)
    conn.close()
    return value


def test_first_sync_downloads_everything(data_dir: Path) -> None:
    source = FakeStrava(six_activities())

    result = run_strava(data_dir, source)

    assert result.exit_code == EXIT_OK
    assert (result.found, result.linked, result.downloaded) == (6, 0, 6)
    folder = data_dir / "strava/activities/2016/03/206"
    assert sorted(p.name for p in folder.iterdir()) == [
        "activity.gpx",
        "activity.json",
        "laps.json",
        "streams.json",
        "summary.json",
    ]
    # El detalle dice "Polar V800": el origen se actualiza tras descargar.
    origins = {r["origin"] for r in _rows(data_dir, "SELECT origin FROM activities WHERE source='strava'")}
    assert origins == {"polar"}
    gpx = (folder / "activity.gpx").read_text()
    assert gpx.count("<trkpt") == 3 and "<gpxtpx:hr>130</gpxtpx:hr>" in gpx
    assert "<time>2016-03-06T08:00:02Z</time>" in gpx


def test_garmin_duplicates_are_linked_not_downloaded(data_dir: Path) -> None:
    activities = [
        strava_activity(303, "2020-01-03T08:00:00Z", external_id="garmin_push_9003"),
        strava_activity(302, "2020-01-02T08:00:30Z", elapsed=3650),  # misma hora ±60 s y duración
        strava_activity(301, "2020-01-01T08:00:00Z", elapsed=1800),  # misma hora, otra duración
    ]
    add_garmin(data_dir, "9003", "2020-01-03T07:59:00Z")
    add_garmin(data_dir, "9002", "2020-01-02T08:00:00Z", duration_s=3600)
    add_garmin(data_dir, "9001", "2020-01-01T08:00:00Z", duration_s=3600)
    source = FakeStrava(activities)

    result = run_strava(data_dir, source)

    assert (result.found, result.linked, result.downloaded) == (3, 2, 1)
    links = _rows(data_dir, "SELECT activity_id, linked_activity_id, method FROM activity_links ORDER BY activity_id")
    assert [tuple(r) for r in links] == [("302", "9002", "start_time"), ("303", "9003", "external_id")]
    assert {c[1] for c in source.item_calls()} == {"301"}
    status = dict(
        tuple(r) for r in _rows(data_dir, "SELECT activity_id, status FROM activities WHERE source='strava'")
    )
    assert status == {"301": "done", "302": "done", "303": "done"}
    linked_row = _rows(data_dir, "SELECT origin, local_path FROM activities WHERE activity_id='303'")[0]
    assert linked_row["origin"] == "garmin" and linked_row["local_path"] is None


def test_incremental_stops_at_first_known(data_dir: Path) -> None:
    source = FakeStrava(six_activities())
    run_strava(data_dir, source)
    source.activities.insert(0, strava_activity(207, "2016-03-07T08:00:00Z"))
    source.calls.clear()

    result = run_strava(data_dir, source)

    assert (result.found, result.downloaded) == (1, 1)
    assert len(source.list_calls()) == 1


def test_dry_run_writes_nothing_and_reports_duplicates(data_dir: Path) -> None:
    add_garmin(data_dir, "9006", "2016-03-06T08:00:10Z")
    before = (data_dir / "trail-harvest.db").read_bytes()
    source = FakeStrava(six_activities())

    result = run_strava(data_dir, source, dry_run=True)

    assert (result.found, result.linked, result.pending) == (6, 1, 5)
    assert not source.item_calls()
    assert (data_dir / "trail-harvest.db").read_bytes() == before
    assert not (data_dir / "strava").exists()


def test_full_backfill_resumes_from_cursor(data_dir: Path) -> None:
    source = FakeStrava(six_activities())
    # Se corta tras la 2.ª página (la 3.ª da un error de autenticación).
    calls = {"n": 0}
    original = source.list_activities

    def flaky(before: int | None, per_page: int):  # type: ignore[no-untyped-def]
        calls["n"] += 1
        if calls["n"] == 3:
            raise AuthRequiredError("401")
        return original(before, per_page)

    source.list_activities = flaky  # type: ignore[method-assign]
    first = run_strava(data_dir, source, full=True, limit=0)
    assert first.exit_code == EXIT_AUTH
    # per_page=2 y el borde se repite: 2 nuevas en la 1.ª página, 1 en la 2.ª
    assert first.found == 3
    assert _state(data_dir, STATE_BACKFILL_COMPLETE) == "0"
    cursor = _state(data_dir, STATE_BACKFILL_BEFORE)
    assert cursor is not None

    source.list_activities = original  # type: ignore[method-assign]
    second = run_strava(data_dir, source, full=True, limit=0)
    assert second.exit_code == EXIT_OK
    assert second.found == 3
    assert _state(data_dir, STATE_BACKFILL_COMPLETE) == "1"
    assert _state(data_dir, STATE_BACKFILL_BEFORE) is None
    count = _rows(data_dir, "SELECT COUNT(*) FROM activities WHERE source='strava'")[0][0]
    assert count == 6


def test_since_until_filter(data_dir: Path) -> None:
    source = FakeStrava(six_activities())

    result = run_strava(data_dir, source, since=date(2016, 3, 3), until=date(2016, 3, 4))

    ids = {r[0] for r in _rows(data_dir, "SELECT activity_id FROM activities WHERE source='strava'")}
    assert ids == {"203", "204"}
    assert result.downloaded == 2


def test_manual_activity_without_streams(data_dir: Path) -> None:
    source = FakeStrava(six_activities()[:1])
    source.no_streams.add("206")

    result = run_strava(data_dir, source)

    assert result.downloaded == 1
    files = dict(
        tuple(r) for r in _rows(data_dir, "SELECT format, status FROM files WHERE activity_id='206'")
    )
    assert files == {
        "detail": "done",
        "streams": "unavailable",
        "laps": "done",
        "gpx": "unavailable",
        "summary": "done",
    }


def test_daily_limit_stops_and_keeps_queue(data_dir: Path) -> None:
    source = FakeStrava(six_activities())
    source.errors["detail:204"].append(DailyLimitError("diario agotado", retry_after=40000))

    result = run_strava(data_dir, source)

    assert result.exit_code == EXIT_TEMPFAIL
    assert result.stopped_reason == "daily_limit"
    assert result.downloaded == 2
    assert result.remaining == 4
    assert result.rate_limits == 0  # no es un bloqueo: no frena el ritmo
    assert result.pace_factor == 1


def test_429_is_retried(data_dir: Path) -> None:
    source = FakeStrava(six_activities()[:2])
    source.errors["laps:206"].append(RateLimitedError("429", retry_after=300))

    result = run_strava(data_dir, source)

    assert result.exit_code == EXIT_OK
    assert result.downloaded == 2
    assert result.rate_limits == 1


def test_resume_reuses_files_already_written(data_dir: Path) -> None:
    source = FakeStrava(six_activities()[:1])
    source.errors["laps:206"].append(KeyboardInterrupt())

    first = run_strava(data_dir, source)
    assert first.stopped_reason == "interrupted"
    assert (data_dir / "strava/activities/2016/03/206/activity.json").exists()

    source.calls.clear()
    second = run_strava(data_dir, source)
    assert second.downloaded == 1
    assert ("detail", "206") not in source.calls  # reutilizado del disco
    assert ("laps", "206") in source.calls


def test_formats_subset(data_dir: Path) -> None:
    source = FakeStrava(six_activities()[:1])

    run_strava(data_dir, source, formats=(Format.DETAIL,))

    assert [c[0] for c in source.item_calls()] == ["detail"]
    summary = json.loads((data_dir / "strava/activities/2016/03/206/summary.json").read_text())
    assert summary["id"] == 206


def test_garmin_and_strava_runs_have_separate_locks(data_dir: Path) -> None:
    from trail_harvest.common.fsutil import RunLock

    data_dir.mkdir(parents=True)
    with RunLock(data_dir / ".lock"):  # Garmin en marcha
        result = run_strava(data_dir, FakeStrava(six_activities()[:1]))
    assert result.exit_code == EXIT_OK


def test_queued_activity_is_linked_if_garmin_caught_up(data_dir: Path) -> None:
    source = FakeStrava(six_activities()[:2])
    run_strava(data_dir, source, limit=0)  # solo listado: las 2 quedan en cola
    add_garmin(data_dir, "9206", "2016-03-06T08:00:20Z")  # el cron de Garmin la trae después
    source.calls.clear()

    result = run_strava(data_dir, source)

    assert (result.linked, result.downloaded) == (1, 1)
    assert {c[1] for c in source.item_calls()} == {"205"}
    row = _rows(data_dir, "SELECT status, local_path FROM activities WHERE activity_id='206'")[0]
    assert (row["status"], row["local_path"]) == ("done", None)
    link = _rows(data_dir, "SELECT linked_activity_id FROM activity_links WHERE activity_id='206'")
    assert link[0][0] == "9206"
