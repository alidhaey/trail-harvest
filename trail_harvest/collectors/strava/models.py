"""Tipos de datos del recolector de Strava."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

from ...common.db import ActivityRecord

SOURCE = "strava"


class Format(StrEnum):
    """Datos que se pueden pedir con ``--formats`` para las actividades exclusivas."""

    DETAIL = "detail"  # activity.json: detalle completo (1 petición)
    STREAMS = "streams"  # streams.json: series por segundo (1 petición)
    LAPS = "laps"  # laps.json: vueltas (1 petición)
    GPX = "gpx"  # activity.gpx generado a partir de los streams (sin petición extra)


DEFAULT_FORMATS: tuple[Format, ...] = (Format.DETAIL, Format.STREAMS, Format.LAPS, Format.GPX)

# Strava guarda el id de Garmin en external_id: "garmin_push_12345678901",
# "garmin_ping_123456789". En las multideporte van varios ids separados por
# guiones (los tramos y la actividad padre): "garmin_push_1-2-3-4".
_GARMIN_EXTERNAL_ID = re.compile(r"^garmin_(?:push|ping)_(\d+(?:-\d+)*)", re.IGNORECASE)


def garmin_ids_from_external(external_id: str | None) -> list[str]:
    """Ids de Garmin que aparecen en ``external_id`` (puede haber varios)."""
    if not external_id:
        return []
    m = _GARMIN_EXTERNAL_ID.match(external_id.strip())
    return m.group(1).split("-") if m else []


def guess_origin(data: dict[str, Any]) -> str | None:
    """Origen probable de la grabación a partir de ``external_id`` y ``device_name``.

    Valores: ``garmin``, ``polar``, ``runtastic``, ``strava`` (app de Strava),
    ``manual`` (introducida a mano) o ``None`` si no se puede saber.
    """
    ext = str(data.get("external_id") or "").lower()
    device = str(data.get("device_name") or "").lower()
    both = f"{ext} {device}"
    if ext.startswith("garmin_") or "garmin" in device:
        return "garmin"
    if "polar" in both:
        return "polar"
    if "runtastic" in both or "adidas" in device:
        return "runtastic"
    if "strava" in device:
        return "strava"
    if data.get("manual"):
        return "manual"
    return None


def _utc_iso(value: Any) -> str | None:
    """``"2018-02-16T14:52:54Z"`` → igual, sin fracciones de segundo."""
    if not value or not isinstance(value, str):
        return None
    text = value.strip().split(".")[0].rstrip("Z")
    return text + "Z" if len(text) == 19 else None


def _local_iso(value: Any) -> str | None:
    """Strava añade una ``Z`` falsa a la hora local: se quita."""
    utc = _utc_iso(value)
    return utc[:-1] if utc else None


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


@dataclass(frozen=True)
class RemoteActivity:
    """Una actividad tal y como la devuelve ``GET /athlete/activities``."""

    activity_id: str
    start_time_utc: str | None
    start_time_local: str | None
    activity_type: str | None
    name: str | None
    distance_m: float | None
    duration_s: float | None  # elapsed_time
    moving_s: float | None
    external_id: str | None
    raw: dict[str, Any] = field(repr=False, compare=False)

    @classmethod
    def from_api(cls, data: dict[str, Any]) -> RemoteActivity:
        activity_id = data.get("id")
        if activity_id is None:
            raise ValueError("Actividad sin id en la respuesta de Strava")
        return cls(
            activity_id=str(activity_id),
            start_time_utc=_utc_iso(data.get("start_date")),
            start_time_local=_local_iso(data.get("start_date_local")),
            activity_type=data.get("sport_type") or data.get("type"),
            name=data.get("name"),
            distance_m=_num(data.get("distance")),
            duration_s=_num(data.get("elapsed_time")),
            moving_s=_num(data.get("moving_time")),
            external_id=data.get("external_id"),
            raw=data,
        )

    @property
    def start_epoch(self) -> int | None:
        if self.start_time_utc is None:
            return None
        dt = datetime.strptime(self.start_time_utc, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
        return int(dt.timestamp())

    @property
    def local_date(self) -> str | None:
        stamp = self.start_time_local or self.start_time_utc
        return stamp[:10] if stamp else None

    def in_range(self, since: date | None, until: date | None) -> bool:
        day = self.local_date
        if day is None:
            return since is None and until is None
        if since is not None and day < since.isoformat():
            return False
        return not (until is not None and day > until.isoformat())

    def to_record(self) -> ActivityRecord:
        return ActivityRecord(
            source=SOURCE,
            activity_id=self.activity_id,
            start_time_utc=self.start_time_utc,
            start_time_local=self.start_time_local,
            activity_type=self.activity_type,
            name=self.name,
            distance_m=self.distance_m,
            duration_s=self.duration_s,
            summary=self.raw,
            origin=guess_origin(self.raw),
        )


@dataclass(frozen=True)
class SyncOptions:
    data_dir: Path
    dry_run: bool = False
    limit: int | None = None
    since: date | None = None
    until: date | None = None
    full: bool = False
    # Pausas base. El límite real lo pone el presupuesto de la API de Strava
    # (100 lecturas/15 min, 1.000/día), que se respeta leyendo sus cabeceras.
    min_delay: float = 1.0
    max_delay: float = 3.0
    batch_size: int = 50
    batch_pause_min: float = 30.0
    batch_pause_max: float = 90.0
    max_cooldowns: int = 1
    formats: tuple[Format, ...] = DEFAULT_FORMATS
    tokens_dir: Path = Path("~/.config/strava")
    # Valores internos (no expuestos en la CLI)
    per_page: int = 200
    max_attempts: int = 5
    request_delay_min: float = 0.5
    request_delay_max: float = 1.5
    cooldown_min: float = 900.0
    cooldown_max: float = 1800.0
    max_pace_factor: float = 8.0
    speedup_after: int = 50

    def args_for_log(self) -> dict[str, Any]:
        return {
            "dry_run": self.dry_run,
            "limit": self.limit,
            "since": self.since.isoformat() if self.since else None,
            "until": self.until.isoformat() if self.until else None,
            "full": self.full,
            "min_delay": self.min_delay,
            "max_delay": self.max_delay,
            "batch_size": self.batch_size,
            "batch_pause": [self.batch_pause_min, self.batch_pause_max],
            "max_cooldowns": self.max_cooldowns,
            "formats": [f.value for f in self.formats],
        }


@dataclass
class SyncResult:
    mode: str
    found: int = 0  # actividades nuevas descubiertas en el listado
    linked: int = 0  # de ellas, duplicados de Garmin (enlazados, no se descargan)
    pending: int = 0  # cola de descarga al empezar la fase de descarga
    downloaded: int = 0
    failed: int = 0
    remaining: int = 0
    stopped_reason: str | None = None
    exit_code: int = 0
    elapsed_s: float = 0.0
    estimated_remaining_s: float | None = None
    rate_limits: int = 0
    cooldowns: int = 0
    pace_factor: float = 1.0
    would_sync: list[RemoteActivity] = field(default_factory=list)  # solo dry-run
    would_link: list[tuple[RemoteActivity, str, str]] = field(default_factory=list)
