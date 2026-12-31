"""Sync de Strava: listado, duplicados de Garmin, descarga, reanudación y límites."""

from __future__ import annotations

import json
import sqlite3
from datetime import date
from pathlib import Path

import pytest

from trail_harvest.collectors.strava.client import AuthRequiredError, DailyLimitError, RateLimitedError
from trail_harvest.collectors.strava.listing import sport_family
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
        strava_activity(301, "2020-01-01T08:00:40Z", elapsed=1800),  # hora cercana, otra duración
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


def test_incremental_stops_after_the_overlap_window(data_dir: Path) -> None:
    source = FakeStrava([strava_activity(200 + n, f"2016-{n:02d}-01T08:00:00Z") for n in range(6, 0, -1)])
    run_strava(data_dir, source)
    source.activities.insert(0, strava_activity(207, "2016-06-02T08:00:00Z"))
    source.calls.clear()

    result = run_strava(data_dir, source, per_page=3)

    # [207, 206 ← conocida, 205 ← a más de 30 días de la 206, para]
    assert (result.found, result.downloaded) == (1, 1)
    assert len(source.list_calls()) == 1


@pytest.mark.parametrize(("day", "found"), [("2016-03-02", 1), ("2016-02-01", 0)])
def test_incremental_finds_late_uploads_within_the_overlap(data_dir: Path, day: str, found: int) -> None:
    source = FakeStrava([strava_activity(3, "2016-03-20T08:00:00Z")])
    run_strava(data_dir, source)

    source.activities.append(strava_activity(2, f"{day}T08:00:00Z"))
    assert run_strava(data_dir, source).found == found
    assert run_strava(data_dir, source, full=True).found == 1 - found


def test_late_upload_already_in_garmin_is_linked(data_dir: Path) -> None:
    source = FakeStrava([strava_activity(3, "2016-03-20T08:00:00Z")])
    run_strava(data_dir, source)

    add_garmin(data_dir, "9002", "2016-03-10T08:00:00Z")
    source.activities.append(strava_activity(2, "2016-03-10T08:00:00Z"))
    result = run_strava(data_dir, source)
    assert (result.found, result.linked, result.downloaded) == (1, 1, 0)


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


def test_same_start_or_garmin_origin_links_despite_duration(data_dir: Path) -> None:
    # Casos reales: Strava guarda garmin_ping_<n> (n no es el id de Garmin) y
    # la duración difiere porque se recortó en una de las dos plataformas.
    trimmed = strava_activity(403, "2026-11-10T06:32:56Z", elapsed=4328, external_id="garmin_ping_655388311617")
    edited = strava_activity(402, "2023-09-18T05:42:46Z", elapsed=2836, external_id="fitfiletools (3).fit")
    near = strava_activity(401, "2023-01-01T08:00:40Z", elapsed=900)
    near["device_name"] = "Garmin fēnix 5S"
    other = strava_activity(400, "2022-01-01T08:00:30Z", elapsed=900)  # ni mismo segundo ni Garmin
    add_garmin(data_dir, "25027880966", "2026-11-10T06:32:56Z", duration_s=2707.6)
    add_garmin(data_dir, "12053256224", "2023-09-18T05:42:46Z", duration_s=3601.6)
    add_garmin(data_dir, "9401", "2023-01-01T08:00:00Z", duration_s=3600)
    add_garmin(data_dir, "9400", "2022-01-01T08:00:00Z", duration_s=3600)

    result = run_strava(data_dir, FakeStrava([trimmed, edited, near, other]), limit=0)

    links = dict(tuple(r) for r in _rows(data_dir, "SELECT activity_id, linked_activity_id FROM activity_links"))
    assert links == {"403": "25027880966", "402": "12053256224", "401": "9401"}
    assert result.linked == 3


def test_garmin_origin_swim_with_start_minutes_apart_is_linked(data_dir: Path) -> None:
    swim = strava_activity(500, "2022-11-22T20:02:12Z", elapsed=2953, external_id="garmin_ping_248168471865")
    stranger = strava_activity(501, "2022-11-23T20:02:12Z", elapsed=2953)  # sin origen Garmin: ±60 s
    add_garmin(data_dir, "10020808461", "2022-11-22T19:59:58Z", duration_s=975.9)
    add_garmin(data_dir, "10020808462", "2022-11-23T19:59:58Z", duration_s=975.9)

    result = run_strava(data_dir, FakeStrava([stranger, swim]), limit=0)

    links = dict(tuple(r) for r in _rows(data_dir, "SELECT activity_id, linked_activity_id FROM activity_links"))
    assert links == {"500": "10020808461"}
    assert result.linked == 1


def test_multisport_leg_links_to_garmin_parent(data_dir: Path) -> None:
    # Caso real: los tramos de una multideporte llevan todos los ids; en la BD
    # de Garmin solo está la actividad padre (3866640556), a otra hora.
    ext = "garmin_push_3866640603-3866640619-3866640556-3866640627"
    ride = strava_activity(601, "2019-07-21T08:20:17Z", elapsed=5408, external_id=ext)
    run = strava_activity(602, "2019-07-21T08:41:23Z", elapsed=1252, external_id=ext)
    add_garmin(data_dir, "3866640556", "2019-07-21T06:50:08Z", duration_s=6151.5)

    result = run_strava(data_dir, FakeStrava([run, ride]), limit=0)

    links = _rows(data_dir, "SELECT activity_id, linked_activity_id, method FROM activity_links ORDER BY activity_id")
    assert [tuple(r) for r in links] == [
        ("601", "3866640556", "external_id"),
        ("602", "3866640556", "external_id"),
    ]
    assert result.linked == 2


# ---- B-009: solo se omite la descarga si el original de Garmin está --------- #


def test_garmin_without_original_is_not_a_duplicate(data_dir: Path) -> None:
    # Ni en error fuera de la cola, ni pendiente, ni descargada sin original:
    # la copia de Strava puede ser la única. Se descarga (duplicado temporal).
    add_garmin(data_dir, "9701", "2024-01-01T08:00:00Z", status="error", attempts=5)
    add_garmin(data_dir, "9702", "2024-01-02T08:00:00Z", status="pending")
    add_garmin(data_dir, "9703", "2024-01-03T08:00:00Z", original=False)
    acts = [  # de la más reciente a la más antigua, como el listado de Strava
        strava_activity(703, "2024-01-03T08:00:00Z", elapsed=3600, external_id="garmin_push_9703"),
        strava_activity(702, "2024-01-02T08:00:10Z", elapsed=3600),
        strava_activity(701, "2024-01-01T08:00:00Z", elapsed=3600, external_id="garmin_ping_1"),
    ]

    result = run_strava(data_dir, FakeStrava(acts))

    assert (result.linked, result.downloaded) == (0, 3)
    assert _rows(data_dir, "SELECT * FROM activity_links") == []


def test_external_id_without_original_does_not_fall_back_to_time(data_dir: Path) -> None:
    # El external_id dice cuál es: si esa no tiene original, no se busca otra por hora.
    add_garmin(data_dir, "9801", "2024-02-01T08:00:00Z", status="pending")
    add_garmin(data_dir, "9802", "2024-02-01T08:00:00Z")  # otra, con original, a la misma hora
    act = strava_activity(801, "2024-02-01T08:00:00Z", elapsed=3600, external_id="garmin_push_9801")

    result = run_strava(data_dir, FakeStrava([act]), limit=0)

    assert result.linked == 0
    assert _rows(data_dir, "SELECT * FROM activity_links") == []


def test_queued_activity_is_downloaded_if_garmin_original_is_still_missing(data_dir: Path) -> None:
    source = FakeStrava(six_activities()[:1])
    run_strava(data_dir, source, limit=0)
    add_garmin(data_dir, "9206", "2016-03-06T08:00:20Z", status="error", attempts=1)  # Garmin falló

    result = run_strava(data_dir, source)

    assert (result.linked, result.downloaded) == (0, 1)
    assert _rows(data_dir, "SELECT * FROM activity_links") == []


# ---- B-008: la ventana ampliada (±15 min) exige tipo compatible y candidato único #


@pytest.mark.parametrize(
    ("activity_type", "family"),
    [
        # Tipos reales de la BD (2026-12-23): Strava y Garmin
        ("Ride", "ride"), ("MountainBikeRide", "ride"), ("indoor_cycling", "ride"),
        ("mountain_biking", "ride"), ("cycling", "ride"),
        ("Swim", "swim"), ("lap_swimming", "swim"), ("open_water_swimming", "swim"),
        ("Run", "run"), ("running", "run"), ("TrailRun", "run"), ("treadmill_running", "run"),
        ("Walk", "walk"), ("walking", "walk"), ("Hike", "walk"), ("hiking", "walk"),
        ("WeightTraining", "strength"), ("strength_training", "strength"),
        ("Kayaking", "paddle"), ("kayaking_v2", "paddle"), ("whitewater_rafting_kayaking", "paddle"),
        ("Tennis", None), ("other", None), ("multi_sport", None), ("Workout", None), (None, None),
    ],
)  # fmt: skip
def test_sport_family(activity_type: str | None, family: str | None) -> None:
    assert sport_family(activity_type) == family


@pytest.mark.parametrize(
    ("start", "garmin_type", "strava_sport", "linked"),
    [
        ("2026-01-10T18:30:00Z", "running", "Ride", 0),  # mismo segundo
        ("2026-01-10T18:30:40Z", "running", "Ride", 0),  # ±60 s y misma duración
        ("2026-01-10T18:30:00Z", "mountain_biking", "Ride", 1),  # misma familia
        ("2026-01-10T18:30:00Z", "hiking", "Walk", 1),
        ("2026-01-10T18:30:00Z", "other", "Tennis", 1),  # sin familia: decide la hora
        ("2026-01-10T18:30:00Z", "multi_sport", "Ride", 1),
    ],
)
def test_same_start_links_only_compatible_sports(
    data_dir: Path, start: str, garmin_type: str, strava_sport: str, linked: int
) -> None:
    """B-018: dos deportes distintos no son la misma actividad aunque empiecen a la vez."""
    add_garmin(data_dir, "9900", "2026-01-10T18:30:00Z", duration_s=3600, activity_type=garmin_type)
    source = FakeStrava([strava_activity(900, start, elapsed=3600, sport=strava_sport)])
    result = run_strava(data_dir, source)
    assert (result.linked, result.downloaded) == (linked, 1 - linked)


def test_external_id_links_even_if_the_sport_was_changed(data_dir: Path) -> None:
    add_garmin(data_dir, "9900", "2026-01-10T18:30:00Z", activity_type="running")
    source = FakeStrava([strava_activity(900, "2026-01-10T18:30:00Z", sport="Ride", external_id="garmin_push_9900")])
    assert run_strava(data_dir, source).linked == 1


def test_garmin_origin_does_not_link_a_different_sport_nearby(data_dir: Path) -> None:
    # Fuerza de 5 min a las 18:30 en Garmin; el ciclismo de Garmin aún no está
    # (Garmin falló en sync --all). El Ride de Strava (garmin_ping) no es la fuerza.
    add_garmin(data_dir, "9901", "2026-01-10T18:30:00Z", duration_s=320, activity_type="strength_training")
    ride = strava_activity(901, "2026-01-10T18:41:00Z", elapsed=3600, sport="Ride", external_id="garmin_ping_1")

    result = run_strava(data_dir, FakeStrava([ride]))

    assert (result.linked, result.downloaded) == (0, 1)
    assert _rows(data_dir, "SELECT * FROM activity_links") == []


def test_garmin_origin_with_several_candidates_is_not_linked(data_dir: Path) -> None:
    # Calentamiento (carrera, 5 min) y carrera en Garmin; la carrera aún sin
    # original (B-009). Sin la regla del candidato único, se enlazaría con el
    # calentamiento, que es del mismo deporte.
    add_garmin(data_dir, "9911", "2026-02-01T08:00:00Z", duration_s=300)
    add_garmin(data_dir, "9912", "2026-02-01T08:10:00Z", status="pending")
    run = strava_activity(911, "2026-02-01T08:12:00Z", elapsed=3600, external_id="garmin_ping_2")

    result = run_strava(data_dir, FakeStrava([run]), limit=0)

    assert result.linked == 0


def test_garmin_origin_unknown_sport_is_not_linked_by_the_wide_window(data_dir: Path) -> None:
    add_garmin(data_dir, "9921", "2026-03-01T10:00:00Z", activity_type="other")
    act = strava_activity(921, "2026-03-01T10:05:00Z", sport="Tennis", external_id="garmin_ping_3")

    assert run_strava(data_dir, FakeStrava([act]), limit=0).linked == 0


def test_strong_evidence_still_links_regardless_of_sport_or_neighbours(data_dir: Path) -> None:
    # Mismo segundo (aunque haya otra actividad cerca): sigue enlazando.
    add_garmin(data_dir, "9931", "2026-04-01T18:30:00Z", duration_s=300, activity_type="strength_training")
    add_garmin(data_dir, "9932", "2026-04-01T18:41:00Z", activity_type="indoor_cycling")
    ride = strava_activity(931, "2026-04-01T18:41:00Z", elapsed=4300, sport="Ride", external_id="garmin_ping_4")

    run_strava(data_dir, FakeStrava([ride]), limit=0)

    links = _rows(data_dir, "SELECT linked_activity_id FROM activity_links WHERE activity_id = '931'")
    assert [r[0] for r in links] == ["9932"]
