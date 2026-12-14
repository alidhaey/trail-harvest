"""Fixtures: cliente de Garmin falso (sin red) y reloj/sleep falsos."""

from __future__ import annotations

import io
import random
import zipfile
from collections import defaultdict, deque
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from trail_harvest.collectors.garmin.client import NotAvailableError
from trail_harvest.collectors.garmin.models import Format, SyncOptions, SyncResult
from trail_harvest.collectors.garmin.sync import run_sync


def make_activity(activity_id: int, day: str, hour: int = 8, type_key: str = "running") -> dict[str, Any]:
    return {
        "activityId": activity_id,
        "activityName": f"Actividad {activity_id}",
        "startTimeLocal": f"{day} {hour:02d}:00:00",
        "startTimeGMT": f"{day} {hour - 1:02d}:00:00",
        "activityType": {"typeKey": type_key},
        "distance": 10000.0,
        "duration": 3600.0,
    }


def fit_bytes(activity_id: str) -> bytes:
    # Cabecera FIT mínima: tamaño 14, versión, perfil, tamaño datos, ".FIT", CRC
    return bytes([14, 0x20, 0, 0, 0, 0, 0, 0]) + b".FIT" + b"\x00\x00" + activity_id.encode()


def zip_with_fit(activity_id: str) -> bytes:
    return zip_of({f"{activity_id}_ACTIVITY.fit": fit_bytes(activity_id)})


def zip_of(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return buf.getvalue()


def gpx_bytes(activity_id: str) -> bytes:
    """GPX como el de las actividades de Runtastic importadas en Garmin (F-020)."""
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<gpx version="1.1" creator="Runtastic: Life is short - live long, http://www.runtastic.com">'
        f"<metadata><name>runtastic_{activity_id}</name></metadata></gpx>\n"
    ).encode()


class FakeSource:
    """Imita ``GarminConnectSource``. ``activities`` va de más reciente a más antigua.

    ``list_errors``: excepciones a lanzar en las próximas llamadas de listado.
    ``download_errors[(id, fmt)]``: excepciones a lanzar (en orden) al descargar.
    ``unavailable``: pares (id, fmt) que dan 404.
    ``originals[id]``: bytes del original de esa actividad (por defecto, un zip con un FIT).
    """

    def __init__(self, activities: list[dict[str, Any]]) -> None:
        self.activities = activities
        self.calls: list[tuple[Any, ...]] = []
        self.list_errors: deque[BaseException] = deque()
        self.download_errors: dict[tuple[str, Format], deque[BaseException]] = defaultdict(deque)
        self.detail_errors: dict[str, deque[BaseException]] = defaultdict(deque)
        self.unavailable: set[tuple[str, Format]] = set()
        self.originals: dict[str, bytes] = {}

    def _filtered(self, since: date | None, until: date | None) -> list[dict[str, Any]]:
        out = []
        for a in self.activities:
            day = a["startTimeLocal"][:10]
            if since and day < since.isoformat():
                continue
            if until and day > until.isoformat():
                continue
            out.append(a)
        return out

    def list_activities(self, start: int, limit: int, since: date | None, until: date | None) -> list[dict[str, Any]]:
        self.calls.append(("list", start, limit))
        if self.list_errors:
            raise self.list_errors.popleft()
        return self._filtered(since, until)[start : start + limit]

    def download(self, activity_id: str, fmt: Format) -> bytes:
        self.calls.append(("download", activity_id, fmt))
        errors = self.download_errors.get((activity_id, fmt))
        if errors:
            raise errors.popleft()
        if (activity_id, fmt) in self.unavailable:
            raise NotAvailableError("404")
        if fmt is Format.ORIGINAL:
            return self.originals.get(activity_id) or zip_with_fit(activity_id)
        return f"<{fmt.value} id='{activity_id}'/>".encode()

    def get_activity(self, activity_id: str) -> dict[str, Any]:
        self.calls.append(("detail", activity_id))
        errors = self.detail_errors.get(activity_id)
        if errors:
            raise errors.popleft()
        return {"activityId": int(activity_id), "detail": True}

    # Ayudas para asserts
    def list_calls(self) -> list[tuple[Any, ...]]:
        return [c for c in self.calls if c[0] == "list"]

    def download_calls(self) -> list[tuple[Any, ...]]:
        return [c for c in self.calls if c[0] in ("download", "detail")]


class FakeSleep:
    def __init__(self) -> None:
        self.calls: list[float] = []

    def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        self.now += 0.01
        return self.now


@pytest.fixture(autouse=True)
def isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Ningún test lee ni escribe la clave/tokens reales del usuario."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    for var in (
        "GARMIN_PERSONAL_API_KEY",
        "GARMIN_EMAIL",
        "GARMIN_PASSWORD",
        "GARMINTOKENS",
        "STRAVA_CLIENT_ID",
        "STRAVA_CLIENT_SECRET",
        "LICHESS_API_TOKEN",
        "CHESSCOM_USERNAME",
        "FICS_USERNAME",
    ):
        monkeypatch.delenv(var, raising=False)
    return home


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    return tmp_path / "data"


@pytest.fixture
def fake_sleep() -> FakeSleep:
    return FakeSleep()


@pytest.fixture
def sync(data_dir: Path, fake_sleep: FakeSleep):  # type: ignore[no-untyped-def]
    """``sync(source, **opciones)`` ejecuta run_sync con pausas falsas."""

    def _run(source: FakeSource, **overrides: Any) -> SyncResult:
        defaults: dict[str, Any] = {
            "data_dir": data_dir,
            "page_size": 3,
            "batch_size": 100,
            "tokens_dir": data_dir / "tokens",
        }
        defaults.update(overrides)
        options = SyncOptions(**defaults)
        return run_sync(
            options,
            lambda: source,
            sleep=fake_sleep,
            rng=random.Random(1234),
            clock=FakeClock(),
        )

    return _run


def ten_activities() -> list[dict[str, Any]]:
    """10 actividades, de la 110 (más reciente, 2026-05-10) a la 101 (2026-05-01)."""
    return [make_activity(100 + n, f"2026-05-{n:02d}") for n in range(10, 0, -1)]
