"""``python -m trail_harvest consolidate`` (F-036).

Solo lee la BD (en modo solo lectura) y escribe en el directorio de
consolidación. Por defecto reescribe un fichero solo si su contenido cambia;
con ``--full`` los reescribe todos.

Protección (B-010): un fichero consolidado nunca se sustituye por otro con
menos partidas (ni por uno vacío) salvo que se pida con ``--allow-shrink``.
``sync`` no borra partidas, así que una reducción indica una anomalía (BD
vacía, restaurada de una copia antigua, de un esquema anterior o
equivocada). El fichero anterior se conserva y el código de salida es 1.
"""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from ..common import db
from ..common.fsutil import atomic_write_bytes
from ..common.runner import EXIT_ITEMS_FAILED, EXIT_OK, EXIT_USAGE
from .chess import PGN_FILENAME, build_chess_pgn, count_games, has_chess_table

log = logging.getLogger("trail_harvest.consolidate")

DEFAULT_DIRNAME = "consolidate"

# Lo que escribe sync en data_dir: la consolidación no puede escribir ahí.
SYNC_DIRS = ("garmin", "strava", "chess", "logs")


class ConsolidateDirError(ValueError):
    """El directorio de consolidación pisaría lo que escribe ``sync``."""


def resolve_dir(data_dir: Path, configured: Path | None) -> Path:
    """Directorio de consolidación: el configurado (relativo a ``data_dir``
    si no es absoluto) o ``<data_dir>/consolidate``.

    Falla si es ``data_dir`` o está dentro de un directorio de ``sync``.
    """
    out = configured.expanduser() if configured is not None else Path(DEFAULT_DIRNAME)
    if not out.is_absolute():
        out = data_dir / out
    resolved, base = out.resolve(), data_dir.resolve()
    if resolved == base:
        raise ConsolidateDirError(f"el directorio de consolidación ({out}) no puede ser la carpeta de datos")
    for d in SYNC_DIRS:
        sync_dir = base / d
        if resolved == sync_dir or sync_dir in resolved.parents:
            raise ConsolidateDirError(
                f"el directorio de consolidación ({out}) no puede estar en {sync_dir}: ahí escribe sync"
            )
    return out


@dataclass(frozen=True)
class Outcome:
    path: Path
    status: str  # 'written' | 'unchanged' | 'would-write' | 'skipped' | 'refused'
    detail: str


def write_if_changed(path: Path, data: bytes, *, full: bool, dry_run: bool) -> str:
    old = path.read_bytes() if path.exists() else None
    if old == data and not full:
        return "unchanged"
    if dry_run:
        return "would-write"
    atomic_write_bytes(path, data)
    return "written"


def consolidate_chess(
    conn: sqlite3.Connection, out_dir: Path, *, full: bool, dry_run: bool, allow_shrink: bool = False
) -> Outcome:
    path = out_dir / PGN_FILENAME
    pgn = build_chess_pgn(conn)
    sources = ", ".join(f"{s} {n}" for s, n in sorted(pgn.by_source.items()))
    detail = f"{pgn.games} partidas" + (f" ({sources})" if sources else "")
    if pgn.skipped:
        detail += f"; {pgn.skipped} sin PGN en la BD, no incluidas"
    if pgn.games == 0 and not path.exists():
        return Outcome(path, "skipped", "no hay partidas")
    old_games = count_games(path.read_bytes()) if path.exists() else 0
    if pgn.games < old_games and not allow_shrink:
        if has_chess_table(conn):
            why = f"la BD da {pgn.games} partidas"
        else:
            why = f"la BD no tiene la tabla chess_games (esquema {db.get_schema_version(conn)})"
        return Outcome(
            path,
            "refused",
            f"{why} y el fichero tiene {old_games} ({old_games} → {pgn.games}). "
            "¿BD vacía, equivocada o restaurada de una copia antigua? Si la reducción "
            "es legítima, vuelve a lanzarlo con --allow-shrink",
        )
    return Outcome(path, write_if_changed(path, pgn.data, full=full, dry_run=dry_run), detail)


STATUS_TEXT = {
    "written": "escrito",
    "unchanged": "sin cambios",
    "would-write": "se escribiría (dry-run)",
    "skipped": "no se genera",
    "refused": "no se sustituye",
}


def run_consolidate(
    data_dir: Path, out_dir: Path, *, full: bool = False, dry_run: bool = False, allow_shrink: bool = False
) -> int:
    path = db.db_path(data_dir)
    if not path.exists():
        log.error("No hay BD en %s: ejecuta antes sync", path)
        return EXIT_USAGE
    try:
        conn = db.connect(path, readonly=True)
        try:
            version = db.get_schema_version(conn)
            if version > db.SCHEMA_VERSION:
                log.error(
                    "La BD está en la versión %d del esquema y este código solo conoce hasta la %d. "
                    "Actualiza trail-harvest.",
                    version,
                    db.SCHEMA_VERSION,
                )
                return EXIT_USAGE
            log.info(
                "consolidate%s%s%s → %s",
                " --full" if full else "",
                " --allow-shrink" if allow_shrink else "",
                " --dry-run" if dry_run else "",
                out_dir,
            )
            try:
                outcomes = [
                    consolidate_chess(conn, out_dir, full=full, dry_run=dry_run, allow_shrink=allow_shrink)
                ]
            except OSError as e:
                log.error("No se pudo escribir en %s: %s", out_dir, e)
                return EXIT_ITEMS_FAILED
        finally:
            conn.close()
    except sqlite3.DatabaseError as e:
        # BD corrupta o que no es SQLite: no se toca nada de lo consolidado (B-010).
        log.error("No se puede leer la BD %s (%s): no se ha escrito nada", path, e)
        return EXIT_ITEMS_FAILED
    for o in outcomes:
        level = logging.ERROR if o.status == "refused" else logging.INFO
        log.log(level, "%-10s %-24s %s", o.path.name, STATUS_TEXT[o.status], o.detail)
    return EXIT_ITEMS_FAILED if any(o.status == "refused" for o in outcomes) else EXIT_OK
