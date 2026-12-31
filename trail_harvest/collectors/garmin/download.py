"""Descarga de una actividad a disco.

Layout (relativo a ``--data-dir``)::

    garmin/activities/YYYY/MM/<activity_id>/
        original.zip     # tal cual lo entrega Garmin
        original.fit     # extraído, si el zip contiene un único .fit
        original.gpx     # extraído, si el zip contiene un único .gpx (F-020)
        original.tcx     # extraído, si el zip contiene un único .tcx (F-020)

Si Garmin entrega el original sin comprimir (un FIT, GPX o TCX suelto), se
guarda solo como ``original.fit``/``.gpx``/``.tcx``, sin ``original.zip``.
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
import zlib
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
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
    # F-020: el original de una actividad importada (p. ej. un GPX de Runtastic).
    # No confundir con ``gpx``/``tcx``, que son exportaciones que genera Garmin.
    "original_gpx": "original.gpx",
    "original_tcx": "original.tcx",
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


def _loose_xml_kind(data: bytes) -> str | None:
    """``original_gpx``/``original_tcx`` si Garmin devolvió un GPX/TCX sin comprimir.

    Se reconoce por el contenido (empieza por ``<`` y su elemento raíz es
    ``<gpx`` o ``<TrainingCenterDatabase`` en los primeros bytes); un zip
    empieza por ``PK`` y nunca coincide.
    """
    head = data[:4096].lstrip(b"\xef\xbb\xbf \t\r\n")
    if not head.startswith(b"<"):
        return None
    if b"<gpx" in head:
        return "original_gpx"
    if b"<TrainingCenterDatabase" in head:
        return "original_tcx"
    return None


# Extensión del único fichero del zip → formato con el que se extrae.
ORIGINAL_KINDS: dict[str, str] = {
    ".fit": "original_fit",
    ".gpx": "original_gpx",
    ".tcx": "original_tcx",
}


@dataclass(frozen=True)
class ExtractedOriginal:
    kind: str  # 'original_fit' | 'original_gpx' | 'original_tcx'
    data: bytes


def extract_single_original(zip_bytes: bytes) -> ExtractedOriginal | None:
    """Devuelve el fichero si el zip contiene exactamente uno .fit, .gpx o .tcx.

    Con cualquier otro contenido (varios ficheros, otra extensión) devuelve
    ``None`` y solo se guarda el zip. Lanza ``InvalidFileError`` si no es un zip.
    """
    try:
        with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
            members = [m for m in zf.infolist() if not m.is_dir()]
            if len(members) == 1:
                kind = ORIGINAL_KINDS.get(Path(members[0].filename).suffix.lower())
                if kind is not None:
                    return ExtractedOriginal(kind, zf.read(members[0]))
            log.info(
                "El zip contiene %d ficheros (%s); se guarda solo el zip",
                len(members),
                ", ".join(m.filename for m in members[:5]) or "vacío",
            )
            return None
    except (zipfile.BadZipFile, zipfile.LargeZipFile, zlib.error, OSError, EOFError) as e:
        raise InvalidFileError(f"El original no es un zip válido: {e}") from e


class ActivityWriter:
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
    w = ActivityWriter(data_dir, activity_rel_dir(activity_id, row["start_time_local"], row["start_time_utc"]))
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
                data = call(partial(source.download, activity_id, fmt), f"{kind} {activity_id}")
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


def _download_original(source: GarminSource, call: Caller[Any], activity_id: str, w: ActivityWriter) -> None:
    data = w.existing("original_zip")
    if data is None:
        # Caso: Garmin devolvió un FIT (o GPX/TCX, F-020) suelto en una ejecución anterior.
        for kind in ORIGINAL_KINDS.values():
            loose = w.existing(kind)
            if loose is not None:
                w.record(kind, loose)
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
        loose_kind = _loose_xml_kind(data)
        if loose_kind is not None:
            log.info("  Garmin devolvió un %s suelto (sin zip)", FILE_NAMES[loose_kind])
            w.write(loose_kind, data)
            return
        extracted = extract_single_original(data)  # valida el zip antes de guardarlo
        w.write("original_zip", data)
    else:
        w.record("original_zip", data)
        extracted = extract_single_original(data)

    if extracted is not None:
        write_extracted(w, extracted)


def write_extracted(w: ActivityWriter, extracted: ExtractedOriginal) -> None:
    """Escribe el original extraído; si ya está en disco igual, solo lo registra."""
    cached = w.existing(extracted.kind)
    if cached is not None and cached == extracted.data:
        w.record(extracted.kind, cached)
    else:
        w.write(extracted.kind, extracted.data)
