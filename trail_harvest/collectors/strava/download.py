"""Descarga de una actividad exclusiva de Strava a disco.

Layout (relativo a ``--data-dir``)::

    strava/activities/YYYY/MM/<activity_id>/
        activity.json    # detail: detalle completo (GET /activities/{id})
        streams.json     # streams: series por punto, indexadas por tipo
        laps.json        # laps: vueltas
        activity.gpx     # gpx: generado a partir de los streams (si hay GPS)
        summary.json     # siempre: resumen del listado

``YYYY/MM`` sale de la hora *local* de la actividad. La API de Strava no
ofrece el fichero original (FIT/GPX/TCX tal como se subió).

Cada fichero se escribe de forma atómica; los que ya existen de una
ejecución cortada se reutilizan sin volver a pedirlos.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, TypeVar
from xml.sax.saxutils import escape, quoteattr

from ...common.db import FileRecord
from ...common.fsutil import atomic_write_bytes, atomic_write_json, remove_stale_tmp, sha256_bytes
from .client import NotAvailableError, StravaSource
from .models import SOURCE, Format, guess_origin

log = logging.getLogger(__name__)

T = TypeVar("T")
Caller = Callable[[Callable[[], T], str], T]

FILE_NAMES: dict[str, str] = {
    "detail": "activity.json",
    "streams": "streams.json",
    "laps": "laps.json",
    "gpx": "activity.gpx",
    "summary": "summary.json",
}


@dataclass
class DownloadOutcome:
    rel_dir: str
    files: list[FileRecord] = field(default_factory=list)
    origin: str | None = None  # recalculado con el detalle (device_name)


def activity_rel_dir(activity_id: str, start_time_local: str | None, start_time_utc: str | None) -> str:
    stamp = start_time_local or start_time_utc
    if stamp and len(stamp) >= 7:
        year, month = stamp[:4], stamp[5:7]
    else:
        year, month = "unknown", "unknown"
    return f"{SOURCE}/activities/{year}/{month}/{activity_id}"


def _json_bytes(obj: Any) -> bytes:
    return (json.dumps(obj, indent=2, ensure_ascii=False, sort_keys=True) + "\n").encode()


class _Writer:
    def __init__(self, data_dir: Path, rel_dir: str) -> None:
        self.rel_dir = rel_dir
        self.abs_dir = data_dir / rel_dir
        self.files: list[FileRecord] = []

    def path(self, kind: str) -> Path:
        return self.abs_dir / FILE_NAMES[kind]

    def existing(self, kind: str) -> bytes | None:
        p = self.path(kind)
        return p.read_bytes() if p.is_file() else None

    def write(self, kind: str, data: bytes) -> None:
        atomic_write_bytes(self.path(kind), data)
        self.record(kind, data)

    def record(self, kind: str, data: bytes) -> None:
        rel = f"{self.rel_dir}/{FILE_NAMES[kind]}"
        self.files.append(FileRecord(kind, rel, len(data), sha256_bytes(data), "done"))

    def unavailable(self, kind: str) -> None:
        self.files.append(FileRecord(kind, None, None, None, "unavailable"))


def download_activity(
    source: StravaSource,
    call: Caller[Any],
    row: sqlite3.Row,
    formats: tuple[Format, ...],
    data_dir: Path,
) -> DownloadOutcome:
    """Descarga lo pedido de una actividad de la cola."""
    activity_id: str = row["activity_id"]
    w = _Writer(data_dir, activity_rel_dir(activity_id, row["start_time_local"], row["start_time_utc"]))
    w.abs_dir.mkdir(parents=True, exist_ok=True)
    remove_stale_tmp(w.abs_dir)
    summary: dict[str, Any] = json.loads(row["summary_json"])
    outcome = DownloadOutcome(rel_dir=w.rel_dir, origin=guess_origin(summary))

    if Format.DETAIL in formats:
        cached = w.existing("detail")
        if cached is not None:
            detail = json.loads(cached)
            w.record("detail", cached)
        else:
            detail = call(lambda: source.get_activity(activity_id), f"detalle {activity_id}")
            w.write("detail", _json_bytes(detail))
        outcome.origin = guess_origin({**summary, **detail}) or outcome.origin

    streams: dict[str, Any] | None = None
    if Format.STREAMS in formats or Format.GPX in formats:
        cached = w.existing("streams")
        if cached is not None:
            streams = json.loads(cached)
            if Format.STREAMS in formats:
                w.record("streams", cached)
        else:
            try:
                streams = call(lambda: source.get_streams(activity_id), f"streams {activity_id}")
            except NotAvailableError:
                log.info("  streams no disponibles para %s (¿actividad manual?)", activity_id)
                if Format.STREAMS in formats:
                    w.unavailable("streams")
            else:
                if Format.STREAMS in formats:
                    w.write("streams", _json_bytes(streams))

    if Format.LAPS in formats:
        cached = w.existing("laps")
        if cached is not None:
            w.record("laps", cached)
        else:
            try:
                laps = call(lambda: source.get_laps(activity_id), f"vueltas {activity_id}")
            except NotAvailableError:
                w.unavailable("laps")
            else:
                w.write("laps", _json_bytes(laps))

    if Format.GPX in formats:
        gpx = streams_to_gpx(summary, streams) if streams else None
        if gpx is None:
            w.unavailable("gpx")
        else:
            w.write("gpx", gpx)

    atomic_write_json(w.path("summary"), summary)
    w.record("summary", w.path("summary").read_bytes())
    outcome.files = w.files
    return outcome


# --------------------------------------------------------------------------- #
# GPX a partir de streams
# --------------------------------------------------------------------------- #


def _data(streams: dict[str, Any], key: str) -> list[Any] | None:
    stream = streams.get(key)
    data = stream.get("data") if isinstance(stream, dict) else None
    return data if isinstance(data, list) else None


def streams_to_gpx(summary: dict[str, Any], streams: dict[str, Any]) -> bytes | None:
    """GPX 1.1 con posición, altitud, hora, pulso, cadencia y temperatura.

    ``None`` si no hay GPS (``latlng``) o no se sabe la hora de inicio.
    """
    latlng = _data(streams, "latlng")
    start_raw = summary.get("start_date")
    if not latlng or not isinstance(start_raw, str):
        return None
    try:
        start = datetime.strptime(start_raw.split(".")[0].rstrip("Z"), "%Y-%m-%dT%H:%M:%S").replace(tzinfo=UTC)
    except ValueError:
        return None
    times = _data(streams, "time")
    altitude = _data(streams, "altitude")
    heartrate = _data(streams, "heartrate")
    cadence = _data(streams, "cadence")
    temp = _data(streams, "temp")

    def at(series: list[Any] | None, i: int) -> Any:
        return series[i] if series is not None and i < len(series) else None

    def stamp(dt: datetime) -> str:
        return dt.strftime("%Y-%m-%dT%H:%M:%SZ")

    name = escape(str(summary.get("name") or ""))
    kind = escape(str(summary.get("sport_type") or summary.get("type") or ""))
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<gpx version="1.1" creator="trail-harvest (generado desde streams de Strava)"',
        '     xmlns="http://www.topografix.com/GPX/1/1"',
        '     xmlns:gpxtpx="http://www.garmin.com/xmlschemas/TrackPointExtension/v1">',
        f"  <metadata><name>{name}</name><time>{stamp(start)}</time></metadata>",
        f"  <trk><name>{name}</name><type>{kind}</type><trkseg>",
    ]
    for i, point in enumerate(latlng):
        if not (isinstance(point, list) and len(point) == 2):
            continue
        lat, lon = point
        parts = [f"    <trkpt lat={quoteattr(f'{lat:.7f}')} lon={quoteattr(f'{lon:.7f}')}>"]
        ele = at(altitude, i)
        if ele is not None:
            parts.append(f"<ele>{ele:.1f}</ele>")
        offset = at(times, i)
        if offset is not None:
            parts.append(f"<time>{stamp(start + timedelta(seconds=float(offset)))}</time>")
        ext = []
        for tag, value in (("atemp", at(temp, i)), ("hr", at(heartrate, i)), ("cad", at(cadence, i))):
            if value is not None:
                ext.append(f"<gpxtpx:{tag}>{int(round(value))}</gpxtpx:{tag}>")
        if ext:
            parts.append(
                "<extensions><gpxtpx:TrackPointExtension>" + "".join(ext) + "</gpxtpx:TrackPointExtension></extensions>"
            )
        parts.append("</trkpt>")
        lines.append("".join(parts))
    lines += ["  </trkseg></trk>", "</gpx>", ""]
    return "\n".join(lines).encode()
