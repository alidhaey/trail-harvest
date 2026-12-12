"""Tipos de datos del recolector de Garmin."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum
from pathlib import Path
from typing import Any

from ...common.db import ActivityRecord

SOURCE = "garmin"


class Format(StrEnum):
    """Formatos que se pueden pedir con ``--formats``."""

    ORIGINAL = "original"  # zip de Garmin + .fit extraído
    GPX = "gpx"
    TCX = "tcx"
    JSON = "json"  # detalle completo de la actividad (get_activity)


class AuthMode(StrEnum):
    """Cómo se autentica ``sync`` (``--auth``)."""

    AUTO = "auto"  # clave de API si existe; si no, tokens de login
    API_KEY = "api-key"  # Garmin Connect Personal API
    LOGIN = "login"  # tokens de garminconnect (subcomando login)


def _iso(value: Any, *, utc: bool) -> str | None:
    """``"2026-05-01 08:00:00.0"`` → ``"2026-05-01T08:00:00"`` (+``Z`` si UTC)."""
    if not value or not isinstance(value, str):
        return None
    text = value.strip().replace(" ", "T").split(".")[0]
    if len(text) == 10:  # solo fecha
        text += "T00:00:00"
    return text + ("Z" if utc else "")


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


@dataclass(frozen=True)
class RemoteActivity:
    """Una actividad tal y como la devuelve el listado de Garmin."""

    activity_id: str
    start_time_utc: str | None
    start_time_local: str | None
    activity_type: str | None
    name: str | None
    distance_m: float | None
    duration_s: float | None
    raw: dict[str, Any] = field(repr=False, compare=False)

    @classmethod
    def from_api(cls, data: dict[str, Any]) -> RemoteActivity:
        activity_id = data.get("activityId")
        if activity_id is None:
            raise ValueError("Actividad sin activityId en la respuesta de Garmin")
        activity_type = data.get("activityType")
        return cls(
            activity_id=str(activity_id),
            start_time_utc=_iso(data.get("startTimeGMT"), utc=True),
            start_time_local=_iso(data.get("startTimeLocal"), utc=False),
            activity_type=activity_type.get("typeKey") if isinstance(activity_type, dict) else None,
            name=data.get("activityName"),
            distance_m=_num(data.get("distance")),
            duration_s=_num(data.get("duration")),
            raw=data,
        )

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
        )


@dataclass(frozen=True)
class SyncOptions:
    data_dir: Path
    dry_run: bool = False
    limit: int | None = None
    since: date | None = None
    until: date | None = None
    full: bool = False
    # Ritmo base (rápido). Se multiplica por el factor adaptativo, que crece
    # si Garmin limita las peticiones y vuelve a ×1 tras rachas sin bloqueos.
    min_delay: float = 2.0
    max_delay: float = 6.0
    batch_size: int = 50
    batch_pause_min: float = 60.0
    batch_pause_max: float = 180.0
    max_cooldowns: int = 3  # enfriamientos seguidos sin avanzar antes de parar
    formats: tuple[Format, ...] = (Format.ORIGINAL,)
    tokens_dir: Path = Path("~/.garminconnect")
    auth: AuthMode = AuthMode.LOGIN  # ya resuelto (nunca AUTO aquí)
    api_key_file: Path | None = None
    # Valores internos (no expuestos en la CLI)
    page_size: int = 50
    max_attempts: int = 5
    request_delay_min: float = 1.0
    request_delay_max: float = 3.0
    cooldown_min: float = 1800.0
    cooldown_max: float = 3600.0
    max_pace_factor: float = 16.0
    speedup_after: int = 50  # descargas seguidas sin bloqueo para acelerar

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
            "auth": self.auth.value,
        }


@dataclass
class SyncResult:
    mode: str
    found: int = 0  # actividades nuevas descubiertas en el listado
    pending: int = 0  # cola de descarga al empezar la fase de descarga
    downloaded: int = 0
    failed: int = 0
    remaining: int = 0  # cola que queda al terminar
    stopped_reason: str | None = None
    exit_code: int = 0
    elapsed_s: float = 0.0
    estimated_remaining_s: float | None = None
    rate_limits: int = 0  # bloqueos (429) recibidos en esta ejecución
    cooldowns: int = 0  # enfriamientos hechos en esta ejecución
    pace_factor: float = 1.0  # factor de ritmo al terminar
    would_sync: list[RemoteActivity] = field(default_factory=list)  # solo dry-run
