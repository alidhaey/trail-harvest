"""Descarga de una actividad a disco.

Layout (relativo a ``--data-dir``)::

    garmin/activities/YYYY/MM/<activity_id>/
        original.zip     # tal cual lo entrega Garmin
        original.fit     # extraído, si el zip contiene un único .fit
        activity.gpx     # si se pide gpx
        activity.tcx     # si se pide tcx
        activity.json    # si se pide json (detalle completo)
        summary.json     # siempre: resumen del listado

``YYYY/MM`` sale de la hora *local* de la actividad.

Cada fichero se escribe de forma atómica. Si una ejecución anterior se cortó
a medias, los ficheros ya completos se reutilizan en vez de volver a pedirlos.
"""

from __future__ import annotations

import io
import json
import logging
import sqlite3
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar

from ...common.db import FileRecord
from ...common.fsutil import atomic_write_bytes, atomic_write_json, remove_stale_tmp, sha256_bytes
from .client import GarminSource, NotAvailableError, SourceError
from .models import SOURCE, Format

log = logging.getLogger(__name__)

T = TypeVar("T")
Caller = Callable[[Callable[[], T], str], T]

# Nombre de fichero → formato registrado en la tabla ``files``.
FILE_NAMES: dict[str, str] = {
    "original_zip": "original.zip",
    "original_fit": "original.fit",
    "gpx": "activity.gpx",
    "tcx": "activity.tcx",
    "json": "activity.json",
    "summary": "summary.json",
}


class InvalidFileError(SourceError):
    """Garmin devolvió algo que no es lo esperado (zip corrupto, etc.)."""


@dataclass(frozen=True)
class DownloadOutcome:
    rel_dir: str
    files: list[FileRecord]


def activity_rel_dir(activity_id: str, start_time_local: str | None, start_time_utc: str | None) -> str:
    stamp = start_time_local or start_time_utc
    if stamp and len(stamp) >= 7:
        year, month = stamp[:4], stamp[5:7]
    else:
        year, month = "unknown", "unknown"
    return f"{SOURCE}/activities/{year}/{month}/{activity_id}"


def _is_fit(data: bytes) -> bool:
    # Cabecera FIT: byte 0 = tamaño de cabecera (12 o 14); bytes 8..11 = ".FIT"
    return len(data) >= 12 and data[8:12] == b".FIT"


def _extract_single_fit(zip_bytes: bytes) -> bytes | None:
    """Devuelve el FIT si el zip contiene exactamente uno; si no, ``None``."""
    try:
        with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
            members = [m for m in zf.infolist() if not m.is_dir()]
            fits = [m for m in members if m.filename.lower().endswith(".fit")]
            if len(members) == 1 and len(fits) == 1:
                return zf.read(fits[0])
            log.info(
                "El zip contiene %d ficheros (%d .fit); se guarda solo el zip",
                len(members),
                len(fits),
            )
            return None
    except zipfile.BadZipFile as e:
        raise InvalidFileError(f"El original no es un zip válido: {e}") from e


class _Writer:
    def __init__(self, data_dir: Path, rel_dir: str) -> None:
        self.data_dir = data_dir
        self.rel_dir = rel_dir
        self.abs_dir = data_dir / rel_dir
        self.files: list[FileRecord] = []

    def rel(self, kind: str) -> str:
        return f"{self.rel_dir}/{FILE_NAMES[kind]}"

    def path(self, kind: str) -> Path:
        return self.abs_dir / FILE_NAMES[kind]

    def existing(self, kind: str) -> bytes | None:
        p = self.path(kind)
        return p.read_bytes() if p.is_file() else None

    def write(self, kind: str, data: bytes) -> None:
        atomic_write_bytes(self.path(kind), data)
        self.record(kind, data)

    def record(self, kind: str, data: bytes) -> None:
        self.files.append(
            FileRecord(kind, self.rel(kind), len(data), sha256_bytes(data), "done")
        )

    def unavailable(self, kind: str) -> None:
        self.files.append(FileRecord(kind, None, None, None, "unavailable"))


def download_activity(
    source: GarminSource,
    call: Caller[Any],
    row: sqlite3.Row,
    formats: tuple[Format, ...],
    data_dir: Path,
) -> DownloadOutcome:
    """Descarga todos los formatos pedidos de una actividad de la cola.

    Lanza ``SourceError`` (fallo de la actividad, se registra y se sigue) o
    ``RetriesExhaustedError``/``AuthRequiredError`` (hay que parar).
    """
    activity_id: str = row["activity_id"]
    w = _Writer(data_dir, activity_rel_dir(activity_id, row["start_time_local"], row["start_time_utc"]))
    w.abs_dir.mkdir(parents=True, exist_ok=True)
    remove_stale_tmp(w.abs_dir)

    for fmt in formats:
        if fmt is Format.ORIGINAL:
            _download_original(source, call, activity_id, w)
        elif fmt in (Format.GPX, Format.TCX):
            kind = fmt.value
            cached = w.existing(kind)
            if cached is not None:
                w.record(kind, cached)
                continue
            try:
                data = call(lambda f=fmt: source.download(activity_id, f), f"{kind} {activity_id}")
            except NotAvailableError:
                log.info("  %s no disponible para %s", kind, activity_id)
                w.unavailable(kind)
                continue
            w.write(kind, data)
        elif fmt is Format.JSON:
            cached = w.existing("json")
            if cached is not None:
                w.record("json", cached)
                continue
            detail = call(lambda: source.get_activity(activity_id), f"detalle {activity_id}")
            payload = (json.dumps(detail, indent=2, ensure_ascii=False, sort_keys=True) + "\n").encode()
            w.write("json", payload)

    summary: dict[str, Any] = json.loads(row["summary_json"])
    atomic_write_json(w.path("summary"), summary)
    w.record("summary", w.path("summary").read_bytes())
    return DownloadOutcome(rel_dir=w.rel_dir, files=w.files)


def _download_original(source: GarminSource, call: Caller[Any], activity_id: str, w: _Writer) -> None:
    data = w.existing("original_zip")
    if data is None:
        fit_only = w.existing("original_fit")
        if fit_only is not None and not w.path("original_zip").exists():
            # Caso: Garmin devolvió un FIT suelto en una ejecución anterior.
            w.record("original_fit", fit_only)
            return
        try:
            data = call(lambda: source.download(activity_id, Format.ORIGINAL), f"original {activity_id}")
        except NotAvailableError:
            # Actividades manuales o importadas sin fichero.
            log.info("  original no disponible para %s", activity_id)
            w.unavailable("original_zip")
            return
        if _is_fit(data):
            w.write("original_fit", data)
            return
        fit = _extract_single_fit(data)  # valida el zip antes de guardarlo
        w.write("original_zip", data)
    else:
        w.record("original_zip", data)
        fit = _extract_single_fit(data)

    if fit is not None:
        cached = w.existing("original_fit")
        if cached is not None and cached == fit:
            w.record("original_fit", cached)
        else:
            w.write("original_fit", fit)
