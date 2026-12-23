"""Cliente de Strava falso (sin red) y ayudas para los tests de Strava."""

from __future__ import annotations

import random
from collections import defaultdict, deque
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from trail_harvest.collectors.strava.client import NotAvailableError
from trail_harvest.collectors.strava.models import SyncOptions, SyncResult
from trail_harvest.collectors.strava.sync import run_sync
from trail_harvest.common import db

from .conftest import FakeClock, FakeSleep


def strava_activity(
    activity_id: int,
    start_utc: str,
    *,
    elapsed: int = 3600,
    moving: int | None = None,
    external_id: str | None = None,
    sport: str = "Run",
    local_offset_h: int = 1,
) -> dict[str, Any]:
    start = datetime.strptime(start_utc, "%Y-%m-%dT%H:%M:%SZ")
    local = start.replace(hour=(start.hour + local_offset_h) % 24)
    return {
        "id": activity_id,
        "name": f"Strava {activity_id}",
        "sport_type": sport,
        "type": sport,
        "start_date": start_utc,
        "start_date_local": local.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "distance": 10000.0,
        "elapsed_time": elapsed,
        "moving_time": moving if moving is not None else elapsed - 60,
        "external_id": external_id,
    }


def _epoch(iso: str) -> int:
    return int(datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC).timestamp())


class FakeStrava:
    """Imita ``StravaApiSource``. ``activities`` va de más reciente a más antigua."""

    def __init__(self, activities: list[dict[str, Any]]) -> None:
        self.activities = activities
        self.calls: list[tuple[Any, ...]] = []
        self.errors: dict[str, deque[BaseException]] = defaultdict(deque)
        self.no_streams: set[str] = set()

    def _maybe_fail(self, key: str) -> None:
        if self.errors.get(key):
            raise self.errors[key].popleft()

    def list_activities(self, before: int | None, per_page: int) -> list[dict[str, Any]]:
        self.calls.append(("list", before, per_page))
        self._maybe_fail("list")
        items = [a for a in self.activities if before is None or _epoch(a["start_date"]) < before]
        return items[:per_page]

    def get_activity(self, activity_id: str) -> dict[str, Any]:
        self.calls.append(("detail", activity_id))
        self._maybe_fail(f"detail:{activity_id}")
        return {"id": int(activity_id), "device_name": "Polar V800", "detail": True}

    def get_streams(self, activity_id: str) -> dict[str, Any]:
        self.calls.append(("streams", activity_id))
        self._maybe_fail(f"streams:{activity_id}")
        if activity_id in self.no_streams:
            raise NotAvailableError("404")
        return {
            "time": {"data": [0, 1, 2]},
            "latlng": {"data": [[40.4, -3.7], [40.41, -3.71], [40.42, -3.72]]},
            "altitude": {"data": [650.0, 651.5, 652.0]},
            "heartrate": {"data": [120, 125, 130]},
        }

    def get_laps(self, activity_id: str) -> list[dict[str, Any]]:
        self.calls.append(("laps", activity_id))
        self._maybe_fail(f"laps:{activity_id}")
        return [{"lap_index": 1, "elapsed_time": 3600}]

    def list_calls(self) -> list[tuple[Any, ...]]:
        return [c for c in self.calls if c[0] == "list"]

    def item_calls(self) -> list[tuple[Any, ...]]:
        return [c for c in self.calls if c[0] != "list"]


def six_activities() -> list[dict[str, Any]]:
    """6 actividades de Strava, de la 206 (2016-03-06) a la 201 (2016-03-01)."""
    return [strava_activity(200 + n, f"2016-03-{n:02d}T08:00:00Z") for n in range(6, 0, -1)]


def add_garmin(
    data_dir: Path,
    activity_id: str,
    start_utc: str,
    duration_s: float = 3600.0,
    *,
    status: str = "done",
    original: bool = True,
    attempts: int = 0,
    activity_type: str = "running",
) -> None:
    """Inserta una actividad de Garmin en la BD (como si ya se hubiera sincronizado).

    Por defecto, descargada con su original (``original_zip`` y ``original_fit``
    en ``files``), como deja ``sync`` de Garmin con los formatos por defecto.
    """
    conn = db.connect(db.db_path(data_dir))
    db.migrate(conn)
    with conn:
        db.insert_pending(
            conn,
            [
                db.ActivityRecord(
                    source="garmin",
                    activity_id=activity_id,
                    start_time_utc=start_utc,
                    start_time_local=start_utc[:-1],
                    activity_type=activity_type,
                    name=f"Garmin {activity_id}",
                    distance_m=10000.0,
                    duration_s=duration_s,
                    summary={"activityId": int(activity_id)},
                )
            ],
            status=status,
        )
        conn.execute(
            "UPDATE activities SET attempts = ? WHERE source = 'garmin' AND activity_id = ?",
            (attempts, activity_id),
        )
    if status == "done":
        rel = f"garmin/{start_utc[:4]}/{start_utc[5:7]}/{activity_id}"
        files = [db.FileRecord("summary", f"{rel}/summary.json", 10, "0" * 64, "done")]
        if original:
            files += [
                db.FileRecord("original_zip", f"{rel}/original.zip", 100, "1" * 64, "done"),
                db.FileRecord("original_fit", f"{rel}/original.fit", 90, "2" * 64, "done"),
            ]
        db.add_files(conn, "garmin", activity_id, files)
    conn.close()


def run_strava(data_dir: Path, source: FakeStrava, sleep: FakeSleep | None = None, **overrides: Any) -> SyncResult:
    defaults: dict[str, Any] = {
        "data_dir": data_dir,
        "per_page": 2,
        "batch_size": 100,
        "tokens_dir": data_dir / "tokens",
    }
    defaults.update(overrides)
    return run_sync(
        SyncOptions(**defaults),
        lambda: source,
        sleep=sleep or FakeSleep(),
        rng=random.Random(7),
        clock=FakeClock(),
    )
