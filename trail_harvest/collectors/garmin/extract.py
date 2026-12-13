"""Mantenimiento local: extraer el original de los zips ya descargados (F-020).

Hasta F-020 solo se extraía ``original.fit``. Los zips de las actividades
importadas en Garmin (p. ej. grabaciones de Runtastic) traen un único
``.gpx`` o ``.tcx`` y se quedaban solo como ``original.zip``. Este paso
recorre esos zips **en local**, sin pedir nada a Garmin, y extrae el
original como hace hoy ``download_activity`` con las actividades nuevas.

- Candidatas: actividades de Garmin ``done`` con ``original_zip`` y sin
  ningún ``original_fit``/``original_gpx``/``original_tcx`` en ``files``.
- Se comprueba el hash del zip contra ``files`` antes de usarlo.
- Cada fichero se escribe de forma atómica y se registra con
  ``db.add_files`` (no cambia el estado ni los intentos de la actividad).
- Idempotente: una segunda ejecución ya no encuentra candidatas; si se
  cortó entre la escritura y el registro, el fichero ya escrito se reutiliza.
- Mismo lock que ``sync`` de Garmin: nunca corren a la vez.
"""

from __future__ import annotations

import logging
import posixpath
import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from ...common import db
from ...common.fsutil import RunLock, remove_stale_tmp, sha256_bytes
from .download import (
    FILE_NAMES,
    ORIGINAL_KINDS,
    ActivityWriter,
    InvalidFileError,
    extract_single_original,
    write_extracted,
)
from .models import SOURCE

log = logging.getLogger("trail_harvest.garmin")

LOCK_FILENAME = ".lock"  # el de ``sync`` de Garmin

_CANDIDATES_SQL = f"""
SELECT a.activity_id, a.start_time_local, a.activity_type, a.name,
       f.rel_path AS zip_path, f.sha256 AS zip_sha256
  FROM activities a
  JOIN files f
    ON f.source = a.source AND f.activity_id = a.activity_id
   AND f.format = 'original_zip' AND f.status = 'done'
 WHERE a.source = ? AND a.status = 'done'
   AND NOT EXISTS (
       SELECT 1 FROM files o
        WHERE o.source = a.source AND o.activity_id = a.activity_id
          AND o.format IN ({", ".join(f"'{k}'" for k in ORIGINAL_KINDS.values())})
          AND o.status = 'done')
 ORDER BY a.start_time_utc
"""


@dataclass
class ExtractResult:
    checked: int = 0
    extracted: Counter[str] = field(default_factory=Counter)  # formato → n
    skipped: int = 0  # el zip no trae un único .fit/.gpx/.tcx
    failed: int = 0

    @property
    def exit_code(self) -> int:
        return 1 if self.failed else 0


def candidates(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(_CANDIDATES_SQL, (SOURCE,)).fetchall()


def run_extract(data_dir: Path, *, dry_run: bool = False) -> ExtractResult:
    """Extrae los originales pendientes. Lanza ``FileNotFoundError`` si no hay BD,
    ``AlreadyRunningError`` (lock) y ``SchemaTooNewError``."""
    path = db.db_path(data_dir)
    if not path.is_file():
        raise FileNotFoundError(f"No hay BD en {path}")
    if dry_run:
        conn = db.connect(path, readonly=True)
        try:
            if db.get_schema_version(conn) > db.SCHEMA_VERSION:
                raise db.SchemaTooNewError(
                    f"La BD es de una versión más nueva del esquema ({db.get_schema_version(conn)})"
                )
            return _process(conn, data_dir, dry_run=True)
        finally:
            conn.close()
    with RunLock(data_dir / LOCK_FILENAME):
        conn = db.connect(path)
        try:
            db.migrate(conn)
            return _process(conn, data_dir, dry_run=False)
        finally:
            conn.close()


def _process(conn: sqlite3.Connection, data_dir: Path, *, dry_run: bool) -> ExtractResult:
    rows = candidates(conn)
    result = ExtractResult(checked=len(rows))
    log.info("Actividades de Garmin con original.zip y sin original extraído: %d", len(rows))
    for row in rows:
        label = f"{row['activity_id']} {(row['start_time_local'] or '')[:10]} {row['activity_type'] or ''}".rstrip()
        try:
            data = (data_dir / row["zip_path"]).read_bytes()
            if row["zip_sha256"] and sha256_bytes(data) != row["zip_sha256"]:
                raise InvalidFileError("el original.zip no coincide con el hash registrado")
            extracted = extract_single_original(data)
        except (OSError, InvalidFileError) as e:
            result.failed += 1
            log.error("  ✗ %s: %s", label, e)
            continue
        if extracted is None:
            result.skipped += 1
            log.info("  · %s: el zip no trae un único .fit/.gpx/.tcx; se deja solo el zip", label)
            continue
        name = FILE_NAMES[extracted.kind]
        if dry_run:
            result.extracted[extracted.kind] += 1
            log.info("  · %s: se extraería %s", label, name)
            continue
        w = ActivityWriter(data_dir, posixpath.dirname(row["zip_path"]))
        try:
            remove_stale_tmp(w.abs_dir)
            write_extracted(w, extracted)
        except OSError as e:
            result.failed += 1
            log.error("  ✗ %s: no se pudo escribir %s: %s", label, name, e)
            continue
        db.add_files(conn, SOURCE, row["activity_id"], w.files)
        result.extracted[extracted.kind] += 1
        log.info("  ✓ %s: %s", label, name)
    return result


def report(result: ExtractResult, *, dry_run: bool) -> None:
    verb = "Se extraerían" if dry_run else "Extraídos"
    detail = ", ".join(f"{FILE_NAMES[k]}: {n}" for k, n in sorted(result.extracted.items()))
    log.info(
        "%s: %d%s · sin un único original: %d · fallidos: %d (de %d revisadas)",
        verb,
        sum(result.extracted.values()),
        f" ({detail})" if detail else "",
        result.skipped,
        result.failed,
        result.checked,
    )
    if dry_run:
        log.info("Dry-run: no se ha escrito nada.")
