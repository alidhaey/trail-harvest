"""Mantenimiento local: enlazar con Garmin exclusivas ya descargadas (F-025).

Los duplicados de Garmin se buscan al listar y justo antes de descargar
(``StravaCollector.before_item``). Una actividad que se descargó como
exclusiva se queda así aunque después Garmin la traiga o mejoren las reglas.
``relink`` repasa esas actividades **en local**, sin pedir nada a Strava, con
las mismas reglas (``find_garmin_duplicate``), y crea los enlaces.

- Candidatas: Strava, ``status='done'``, con carpeta (``local_path``) y sin
  fila en ``activity_links``.
- Se usa el resumen del listado completado con el detalle guardado
  (``activity.json``), que trae ``device_name``: así una actividad grabada
  con un Garmin se reconoce como tal (ventana de ±15 min), como al listar.
- Al enlazar se **conservan** los ficheros, ``local_path`` y el estado: solo
  se añade la fila de ``activity_links``.
- Idempotente: una actividad enlazada deja de ser candidata.
- Lock de Strava (``.lock-strava``): no corre a la vez que ``sync`` de Strava.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ...common import db
from ...common.fsutil import RunLock
from ...common.runner import describe
from .listing import GARMIN, find_garmin_duplicate
from .models import SOURCE, RemoteActivity
from .sync import LOCK_FILENAME

log = logging.getLogger("trail_harvest.strava")

_CANDIDATES_SQL = """
SELECT a.*, f.rel_path AS detail_path
  FROM activities a
  LEFT JOIN files f
    ON f.source = a.source AND f.activity_id = a.activity_id
   AND f.format = 'detail' AND f.status = 'done'
 WHERE a.source = ? AND a.status = 'done' AND a.local_path IS NOT NULL
   AND NOT EXISTS (
       SELECT 1 FROM activity_links l
        WHERE l.source = a.source AND l.activity_id = a.activity_id)
 ORDER BY a.start_time_utc
"""


@dataclass
class Link:
    activity_id: str
    garmin_id: str
    method: str
    label: str


@dataclass
class RelinkResult:
    checked: int = 0
    links: list[Link] = field(default_factory=list)
    failed: int = 0  # resumen ilegible

    @property
    def exit_code(self) -> int:
        return 1 if self.failed else 0


def candidates(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(_CANDIDATES_SQL, (SOURCE,)).fetchall()


def _activity_data(row: sqlite3.Row, data_dir: Path) -> dict[str, Any]:
    """Resumen del listado + detalle guardado (si existe y se puede leer)."""
    data: dict[str, Any] = json.loads(row["summary_json"])
    if row["detail_path"]:
        try:
            detail = json.loads((data_dir / row["detail_path"]).read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            log.debug("  %s: detalle ilegible (%s); se usa solo el resumen", row["activity_id"], e)
        else:
            if isinstance(detail, dict):
                data = {**data, **detail}
    return data


def run_relink(data_dir: Path, *, dry_run: bool = False) -> RelinkResult:
    """Lanza ``FileNotFoundError`` si no hay BD, ``AlreadyRunningError`` (lock)
    y ``SchemaTooNewError``."""
    path = db.db_path(data_dir)
    if not path.is_file():
        raise FileNotFoundError(f"No hay BD en {path}")
    if dry_run:
        conn = db.connect(path, readonly=True)
        try:
            version = db.get_schema_version(conn)
            if version > db.SCHEMA_VERSION:
                raise db.SchemaTooNewError(f"La BD es de una versión más nueva del esquema ({version})")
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


def _process(conn: sqlite3.Connection, data_dir: Path, *, dry_run: bool) -> RelinkResult:
    rows = candidates(conn)
    result = RelinkResult(checked=len(rows))
    log.info("Exclusivas de Strava descargadas y sin enlazar: %d", len(rows))
    for row in rows:
        label = describe(row["activity_id"], row["start_time_local"], row["activity_type"], row["name"])
        try:
            activity = RemoteActivity.from_api(_activity_data(row, data_dir))
        except (ValueError, TypeError) as e:
            result.failed += 1
            log.error("  ✗ %s: resumen ilegible (%s)", label, e)
            continue
        match = find_garmin_duplicate(conn, activity)
        if match is None:
            log.debug("  %s: sigue siendo exclusiva", label)
            continue
        garmin_id, method = match
        if not dry_run:
            with conn:
                db.add_link(conn, SOURCE, row["activity_id"], GARMIN, garmin_id, method)
        result.links.append(Link(row["activity_id"], garmin_id, method, label))
        verb = "se enlazaría" if dry_run else "enlazada"
        log.info("  %s %s → Garmin %s (%s)", "·" if dry_run else "✓", label, garmin_id, f"{verb}, {method}")
    return result


def report(result: RelinkResult, *, dry_run: bool) -> None:
    verb = "Se enlazarían" if dry_run else "Enlazadas"
    by_method: dict[str, int] = {}
    for link in result.links:
        by_method[link.method] = by_method.get(link.method, 0) + 1
    detail = ", ".join(f"{m}: {n}" for m, n in sorted(by_method.items()))
    log.info(
        "%s: %d%s · siguen exclusivas: %d · ilegibles: %d (de %d revisadas)",
        verb,
        len(result.links),
        f" ({detail})" if detail else "",
        result.checked - len(result.links) - result.failed,
        result.failed,
        result.checked,
    )
    if result.links and not dry_run:
        log.info("Sus ficheros se conservan; la línea de vida ya no las cuenta dos veces.")
    if dry_run:
        log.info("Dry-run: no se ha escrito nada.")
