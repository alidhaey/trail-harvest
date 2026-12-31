"""Fichero de cada día y su índice en la BD.

``<data-dir>/garmin/health/YYYY/MM/YYYY-MM-DD.json``::

    {"format": 1, "source": "garmin", "day": "2026-12-23",
     "metrics": {"sleep": {"fetched_at": "…Z", "response": …}, …}}

Son datos de salud: carpetas 0700 y ficheros 0600, y en la BD (que puede
leer cualquier usuario del equipo) solo va el índice, sin ningún valor.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from ...common import db
from ...common.fsutil import atomic_write_bytes, remove_stale_tmp, sha256_bytes

SOURCE = "garmin"
HEALTH_DIR = "garmin/health"
FILE_FORMAT = 1
DIR_MODE, FILE_MODE = 0o700, 0o600


class DayFileError(Exception):
    """El fichero del día existe pero no se entiende: no se toca."""


def rel_path(day: str) -> str:
    return f"{HEALTH_DIR}/{day[:4]}/{day[5:7]}/{day}.json"


def load_day(data_dir: Path, day: str) -> dict[str, Any]:
    """``metrics`` del fichero del día; vacío si no existe."""
    path = data_dir / rel_path(day)
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        raise DayFileError(f"{rel_path(day)} no se puede leer ({type(e).__name__}); no se modifica") from e
    if (
        not isinstance(doc, dict)
        or doc.get("format") != FILE_FORMAT
        or doc.get("day") != day
        or not isinstance(doc.get("metrics"), dict)
    ):
        raise DayFileError(f"{rel_path(day)} no tiene el formato esperado; no se modifica")
    metrics: dict[str, Any] = doc["metrics"]
    return metrics


def _private_dirs(data_dir: Path, day: str) -> Path:
    (data_dir / SOURCE).mkdir(parents=True, exist_ok=True)
    current = data_dir / HEALTH_DIR
    for path in (current, current / day[:4], current / day[:4] / day[5:7]):
        path.mkdir(mode=DIR_MODE, exist_ok=True)
        current = path
    return current


def write_day(data_dir: Path, day: str, metrics: dict[str, Any]) -> tuple[db.HealthFile, bool]:
    """Deja el fichero del día con ``metrics``. Devuelve su registro y si ha hecho falta escribir."""
    remove_stale_tmp(_private_dirs(data_dir, day))
    doc = {"format": FILE_FORMAT, "source": SOURCE, "day": day, "metrics": metrics}
    # Compacto: las muestras de pulso son cientos de pares por día.
    data = (json.dumps(doc, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode()
    rel = rel_path(day)
    path = data_dir / rel
    changed = not path.is_file() or path.read_bytes() != data
    if changed:
        atomic_write_bytes(path, data, mode=FILE_MODE)
    return db.HealthFile(SOURCE, day, rel, len(data), sha256_bytes(data)), changed


def denied(conn: sqlite3.Connection) -> dict[tuple[str, str], str]:
    """``(día, tipo) → último instante en que se pidió``, de lo que Garmin denegó (403)."""
    rows = conn.execute(
        "SELECT day, metric, checked_at FROM health_metrics WHERE source = ? AND status = 'unavailable'", (SOURCE,)
    )
    return {(r[0], r[1]): r[2] for r in rows}


def checked_at(conn: sqlite3.Connection | None) -> dict[tuple[str, str], str]:
    """``(día, tipo) → último instante en que se pidió``."""
    if conn is None or db.get_schema_version(conn) < 4:
        return {}  # dry-run sobre una BD aún sin migrar
    rows = conn.execute("SELECT day, metric, checked_at FROM health_metrics WHERE source = ?", (SOURCE,))
    return {(r[0], r[1]): r[2] for r in rows}
