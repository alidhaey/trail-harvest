"""``python -m trail_harvest verify`` (F-040): comprueba la integridad de lo descargado.

Solo lee. No escribe en la carpeta de datos (ni log, ni lock, ni ``-wal``),
no repara nada, no usa la red y no toca ``~/.config``. El informe va a la
salida estándar y, con ``--report``, a un fichero fuera de la carpeta de
datos. Al terminar una comprobación de todo (sin ``--quick`` ni ``--source``)
anota la fecha en ``~/.local/state/trail-harvest/``, para que ``sync`` pueda
recordar que toca otra (F-054).

Comprueba:

- **BD**: versión del esquema, ``quick_check`` (``integrity_check`` con
  ``--full``) y ``foreign_key_check``.
- **Ficheros** registrados en ``files``: que existen y que coinciden su
  tamaño y su sha256 (sin sha256 con ``--quick``).
- **Actividades**: carpeta de las descargadas, original de Garmin, detalle de
  las exclusivas de Strava, errores que ya no se reintentan, pendientes.
- **Enlaces** Strava → Garmin: que el destino tiene original, que cada
  actividad de Strava tiene uno solo y que las reglas actuales
  (``find_garmin_duplicate``) lo seguirían creando.
- **Permisos**: que la carpeta de datos solo la puede abrir su dueño (F-055).
- **Datos de salud**: que el fichero de cada día está, no ha cambiado y solo
  lo puede leer su dueño.
- **Huérfanos** en ``garmin/`` y ``strava/``: ficheros que no están en
  ``files``, temporales que quedaron de un corte, carpetas vacías.
- **Ajedrez**: que cada partida está en su fichero mensual en bruto y que
  cada partida de esos ficheros está en la BD.
- **Consolidación**: que ``chess.pgn`` corresponde a la BD.

Niveles: ``error`` (datos que faltan o no coinciden), ``warning`` (algo que
revisar), ``info`` y ``expected`` (situaciones normales que conviene contar,
como un formato que el proveedor no ofrece). Código de salida: 0 sin errores
(con ``--strict``, tampoco avisos), 1 si hay alguno, 2 si no se puede empezar.
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import shlex
import sqlite3
import sys
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TextIO

from .common import chess as chess_common
from .common import db
from .common.fsutil import TMP_SUFFIX, atomic_write_bytes
from .common.runner import EXIT_INTERRUPTED, EXIT_ITEMS_FAILED, EXIT_OK, EXIT_USAGE

REPORT_FORMAT = 1

ERROR, WARNING, INFO, EXPECTED = "error", "warning", "info", "expected"
LEVELS = (ERROR, WARNING, INFO, EXPECTED)
LEVEL_TEXT = {ERROR: "errores", WARNING: "avisos", INFO: "información", EXPECTED: "esperado"}

ACTIVITY_SOURCES = ("garmin", "strava")
CHESS_SOURCES = ("lichess", "chesscom", "fics")
SOURCES = (*ACTIVITY_SOURCES, *CHESS_SOURCES)
CHESS_DIR = "chess"
# Mismo valor por defecto que ``--max-attempts`` de los recolectores: con
# más intentos, ``sync`` ya no reintenta la actividad por su cuenta.
MAX_ATTEMPTS = 5
EXAMPLES = 3  # ejemplos por tipo de hallazgo en el resumen (todos con -v)


@dataclass(frozen=True, order=True)
class Finding:
    level: str
    check: str
    source: str | None = None
    id: str | None = None
    path: str | None = None
    message: str = ""


@dataclass
class Report:
    data_dir: str
    options: dict[str, Any]
    findings: list[Finding] = field(default_factory=list)
    checked: Counter[str] = field(default_factory=Counter)

    def add(self, level: str, check: str, message: str, *, source: str | None = None,
            id: str | None = None, path: str | None = None) -> None:  # fmt: skip
        self.findings.append(Finding(level, check, source, id, path, message))

    def totals(self) -> dict[str, int]:
        counts = Counter(f.level for f in self.findings)
        return {level: counts.get(level, 0) for level in LEVELS}

    def sorted_findings(self) -> list[Finding]:
        order = {level: i for i, level in enumerate(LEVELS)}
        return sorted(self.findings, key=lambda f: (order[f.level], f.check, f.source or "", f.id or "", f.path or ""))

    def exit_code(self, *, strict: bool) -> int:
        totals = self.totals()
        if totals[ERROR] or (strict and totals[WARNING]):
            return EXIT_ITEMS_FAILED
        return EXIT_OK

    def to_json(self) -> dict[str, Any]:
        return {
            "format": REPORT_FORMAT,
            "checked_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "data_dir": self.data_dir,
            "options": self.options,
            "checked": dict(sorted(self.checked.items())),
            "totals": self.totals(),
            "findings": [asdict(f) for f in self.sorted_findings()],
        }


class VerifyError(Exception):
    """No se puede verificar (opciones o carpeta no válidas): código 2."""


# --------------------------------------------------------------------------- #
# Locks y apertura de la BD sin escribir nada
# --------------------------------------------------------------------------- #


def _proc_locked_inodes() -> set[tuple[int, int, int]] | None:
    """``(major, minor, inodo)`` con un lock, según ``/proc/locks`` (Linux)."""
    try:
        text = Path("/proc/locks").read_text(encoding="ascii", errors="replace")
    except OSError:
        return None
    held: set[tuple[int, int, int]] = set()
    for line in text.splitlines():
        parts = line.split()
        # "1: FLOCK  ADVISORY  WRITE 2567 fe:04:22282296 0 EOF"; las que
        # esperan llevan "->" delante del tipo.
        for part in parts:
            bits = part.split(":")
            if len(bits) == 3 and all(bits) and bits[2].isdigit():
                with contextlib.suppress(ValueError):
                    held.add((int(bits[0], 16), int(bits[1], 16), int(bits[2])))
                break
    return held


def held_locks(data_dir: Path) -> list[Path]:
    """Locks de los recolectores (``.lock*``) que tiene algún proceso.

    En Linux se mira ``/proc/locks``: no se toca el fichero, así que no se
    puede estorbar a una sync que arranque justo ahora. Si no está, se prueba
    un ``flock`` compartido no bloqueante sobre un descriptor de solo lectura.
    """
    locks = sorted(p for p in data_dir.glob(".lock*") if p.is_file() and not p.name.endswith(TMP_SUFFIX))
    proc = _proc_locked_inodes()
    held: list[Path] = []
    for lock in locks:
        try:
            st = lock.stat()
        except OSError:
            continue
        if proc is not None:
            if (os.major(st.st_dev), os.minor(st.st_dev), st.st_ino) in proc:
                held.append(lock)
            continue
        try:
            fd = os.open(lock, os.O_RDONLY)
        except OSError:
            continue
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            held.append(lock)
        else:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)
    return held


def open_readonly(path: Path, *, writer_active: bool) -> tuple[sqlite3.Connection, bool]:
    """Abre la BD sin escribir en disco. Devuelve ``(conexión, inmutable)``.

    Se abre como ``immutable`` (SQLite no toca nada en disco) si no hay
    ``-wal`` (nadie tiene la BD abierta para escribir; abrir en ``ro`` lo
    crearía, B-001) o si está vacío y no hay ninguna sync en marcha (un resto
    de una sesión anterior). Si no, hay que leer el ``-wal`` en modo ``ro``,
    que puede actualizar el ``-shm`` que ya existe; se informa de ello.
    """
    wal = path.with_name(path.name + "-wal")
    try:
        wal_size: int | None = wal.stat().st_size
    except FileNotFoundError:
        wal_size = None
    immutable = wal_size is None or (wal_size == 0 and not writer_active)
    flags = "mode=ro&immutable=1" if immutable else "mode=ro"
    conn = sqlite3.connect(f"file:{path}?{flags}", uri=True)
    conn.row_factory = sqlite3.Row
    return conn, immutable


# --------------------------------------------------------------------------- #
# Comprobaciones
# --------------------------------------------------------------------------- #


def _hash_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def _placeholders(values: Iterable[str]) -> tuple[str, list[str]]:
    vals = list(values)
    return ",".join("?" * len(vals)), vals


def check_database(conn: sqlite3.Connection, report: Report, *, full: bool) -> int | None:
    """Versión, integridad y claves ajenas. ``None`` si no se debe seguir."""
    version = db.get_schema_version(conn)
    report.checked["schema_version"] = version
    if version > db.SCHEMA_VERSION:
        report.add(ERROR, "db.schema", f"la BD está en la versión {version} del esquema y este código solo "
                   f"conoce hasta la {db.SCHEMA_VERSION}: actualiza trail-harvest; no se comprueba nada más")  # fmt: skip
        return None
    if version < db.SCHEMA_VERSION:
        report.add(WARNING, "db.schema", f"la BD está en la versión {version} del esquema (la actual es la "
                   f"{db.SCHEMA_VERSION}); la próxima sync la migra. Se comprueba solo lo que ya existe")  # fmt: skip
    pragma = "integrity_check" if full else "quick_check"
    problems = [row[0] for row in conn.execute(f"PRAGMA {pragma}")]
    if problems != ["ok"]:
        for problem in problems[:50]:
            report.add(ERROR, "db.integrity", f"{pragma}: {problem}")
    for row in conn.execute("PRAGMA foreign_key_check"):
        report.add(ERROR, "db.foreign_keys", f"la tabla {row[0]} (fila {row[1]}) apunta a una fila que no existe en {row[2]}")
    return version


def check_files(conn: sqlite3.Connection, data_dir: Path, report: Report, sources: list[str], *, quick: bool) -> None:
    marks, vals = _placeholders(sources)
    rows = conn.execute(
        f"SELECT source, activity_id, format, rel_path, size_bytes, sha256, status FROM files "
        f"WHERE source IN ({marks}) ORDER BY source, rel_path",
        vals,
    )
    for row in rows:
        source, aid, fmt = row["source"], row["activity_id"], row["format"]
        if row["status"] == "unavailable":
            report.add(EXPECTED, "file.unavailable", f"el proveedor no ofrece {fmt}", source=source, id=aid)
            continue
        report.checked["files"] += 1
        rel = row["rel_path"]
        if not rel:
            report.add(ERROR, "file.no_path", f"{fmt} figura como descargado pero sin ruta", source=source, id=aid)
            continue
        path = data_dir / rel
        try:
            size = path.stat().st_size
        except FileNotFoundError:
            report.add(ERROR, "file.missing", f"falta {fmt}", source=source, id=aid, path=rel)
            continue
        except OSError as e:
            report.add(ERROR, "file.unreadable", f"no se puede leer {fmt}: {e}", source=source, id=aid, path=rel)
            continue
        if row["size_bytes"] is not None and size != row["size_bytes"]:
            report.add(ERROR, "file.size", f"{fmt}: mide {size} bytes y la BD dice {row['size_bytes']}",
                       source=source, id=aid, path=rel)  # fmt: skip
            continue
        if quick or not row["sha256"]:
            continue
        try:
            digest = _hash_file(path)
        except OSError as e:
            report.add(ERROR, "file.unreadable", f"no se puede leer {fmt}: {e}", source=source, id=aid, path=rel)
            continue
        report.checked["files_hashed"] += 1
        report.checked["bytes_hashed"] += size
        if digest != row["sha256"]:
            report.add(ERROR, "file.sha256", f"{fmt}: el sha256 no coincide con el registrado (¿corrupto o modificado?)",
                       source=source, id=aid, path=rel)  # fmt: skip


def check_health(conn: sqlite3.Connection, data_dir: Path, report: Report, *, quick: bool) -> None:
    """Datos diarios de salud (F-048): que cada día tiene su fichero, intacto y privado."""
    for row in conn.execute("SELECT source, day, rel_path, size_bytes, sha256 FROM health_files ORDER BY source, day"):
        source, day, rel = row["source"], row["day"], row["rel_path"]
        report.checked["health_days"] += 1
        path = data_dir / rel
        try:
            st = path.stat()
            digest = None if quick or st.st_size != row["size_bytes"] else _hash_file(path)
        except FileNotFoundError:
            report.add(ERROR, "health.missing", "falta el fichero del día", source=source, id=day, path=rel)
            continue
        except OSError as e:
            report.add(ERROR, "health.unreadable", f"no se puede leer: {e}", source=source, id=day, path=rel)
            continue
        if st.st_size != row["size_bytes"]:
            report.add(ERROR, "health.size", f"mide {st.st_size} bytes y la BD dice {row['size_bytes']}",
                       source=source, id=day, path=rel)  # fmt: skip
        elif digest is not None and digest != row["sha256"]:
            report.add(ERROR, "health.sha256", "el sha256 no coincide con el registrado (¿corrupto o modificado?)",
                       source=source, id=day, path=rel)  # fmt: skip
        if st.st_mode & 0o077:
            report.add(WARNING, "health.permissions", "lo pueden leer otros usuarios (debería ser 600)",
                       source=source, id=day, path=rel)  # fmt: skip


def _original_formats() -> tuple[str, ...]:
    from .collectors.strava.listing import GARMIN_ORIGINAL_FORMATS

    return GARMIN_ORIGINAL_FORMATS


def check_activities(conn: sqlite3.Connection, data_dir: Path, report: Report, sources: list[str], version: int) -> None:
    marks, vals = _placeholders(sources)
    done_formats: dict[tuple[str, str], set[str]] = defaultdict(set)
    for row in conn.execute(
        f"SELECT source, activity_id, format FROM files WHERE status = 'done' AND source IN ({marks})", vals
    ):
        done_formats[(row[0], row[1])].add(row[2])
    linked: set[str] = set()
    if version >= 2:
        linked = {r[0] for r in conn.execute("SELECT activity_id FROM activity_links WHERE source = 'strava'")}
    originals = set(_original_formats())

    rows = conn.execute(
        f"SELECT source, activity_id, status, attempts, local_path, error_msg FROM activities "
        f"WHERE source IN ({marks}) ORDER BY source, start_time_utc, activity_id",
        vals,
    )
    for row in rows:
        source, aid, status = row["source"], row["activity_id"], row["status"]
        report.checked[f"activities_{source}"] += 1
        if status == "pending":
            report.add(INFO, "activity.pending", "pendiente de descargar: la próxima sync lo intenta", source=source, id=aid)
            continue
        if status == "error":
            msg = row["error_msg"] or "sin mensaje"
            if row["attempts"] >= MAX_ATTEMPTS:
                report.add(WARNING, "activity.error_exhausted", f"{row['attempts']} intentos fallidos, sync ya no lo "
                           f"reintenta (--max-attempts): {msg}", source=source, id=aid)  # fmt: skip
            else:
                report.add(INFO, "activity.error", f"falló {row['attempts']} vez/veces, se reintentará: {msg}",
                           source=source, id=aid)  # fmt: skip
            continue
        local = row["local_path"]
        formats = done_formats.get((source, aid), set())
        if local is None:
            if source == "strava" and aid in linked:
                report.add(EXPECTED, "activity.linked", "duplicado de Garmin: no se descarga", source=source, id=aid)
            else:
                report.add(ERROR, "activity.no_files", "figura como descargada pero no tiene carpeta ni enlace",
                           source=source, id=aid)  # fmt: skip
            continue
        if not (data_dir / local).is_dir():
            report.add(ERROR, "activity.dir_missing", "falta la carpeta de la actividad", source=source, id=aid, path=local)
        if source == "garmin" and not formats & originals:
            report.add(WARNING, "activity.no_original", "descargada sin ningún original (FIT/GPX/TCX/ZIP)",
                       source=source, id=aid, path=local)  # fmt: skip
        if source == "strava" and "detail" not in formats:
            report.add(ERROR, "activity.no_detail", "exclusiva de Strava sin el detalle (activity.json)",
                       source=source, id=aid, path=local)  # fmt: skip


def _strava_activity(conn: sqlite3.Connection, data_dir: Path, row: sqlite3.Row) -> Any:
    from .collectors.strava.models import RemoteActivity

    data: dict[str, Any] = json.loads(row["summary_json"])
    detail = conn.execute(
        "SELECT rel_path FROM files WHERE source = 'strava' AND activity_id = ? AND format = 'detail' AND status = 'done'",
        (row["activity_id"],),
    ).fetchone()
    if detail and detail[0]:
        with contextlib.suppress(OSError, ValueError):
            extra = json.loads((data_dir / detail[0]).read_text(encoding="utf-8"))
            if isinstance(extra, dict):
                data = {**data, **extra}
    return RemoteActivity.from_api(data)


def check_links(conn: sqlite3.Connection, data_dir: Path, report: Report) -> None:
    from .collectors.strava.listing import _original_available, find_garmin_duplicate

    rows = conn.execute(
        "SELECT l.activity_id, l.linked_source, l.linked_activity_id, l.method, a.summary_json "
        "FROM activity_links l JOIN activities a ON a.source = l.source AND a.activity_id = l.activity_id "
        "WHERE l.source = 'strava' ORDER BY l.activity_id, l.linked_activity_id"
    ).fetchall()
    per_strava: Counter[str] = Counter(r["activity_id"] for r in rows)
    per_garmin: dict[str, list[str]] = defaultdict(list)
    for row in rows:
        report.checked["links"] += 1
        sid, target, gid = row["activity_id"], row["linked_source"], row["linked_activity_id"]
        if target != "garmin":
            continue
        per_garmin[gid].append(sid)
        if not _original_available(conn, gid):
            report.add(WARNING, "link.target_no_original", f"enlazada a Garmin {gid}, que no tiene el original "
                       "descargado: la de Strava podría ser la única copia", source="strava", id=sid)  # fmt: skip
        if row["method"] == "manual":
            continue
        try:
            activity = _strava_activity(conn, data_dir, row)
        except (ValueError, TypeError) as e:
            report.add(WARNING, "link.unreadable", f"no se puede leer el resumen para revisar el enlace: {e}",
                       source="strava", id=sid)  # fmt: skip
            continue
        match = find_garmin_duplicate(conn, activity)
        if match is None or match[0] != gid:
            now = "ninguna (sería exclusiva)" if match is None else f"Garmin {match[0]} ({match[1]})"
            report.add(WARNING, "link.rule_changed", f"enlazada a Garmin {gid} ({row['method']}); con las reglas "
                       f"actuales sería {now}", source="strava", id=sid)  # fmt: skip
    for sid, n in sorted(per_strava.items()):
        if n > 1:
            report.add(WARNING, "link.multiple", f"enlazada a {n} actividades", source="strava", id=sid)
    for gid, sids in sorted(per_garmin.items()):
        if len(sids) > 1:
            report.add(INFO, "link.shared_target", f"{len(sids)} de Strava enlazadas a la misma (multideporte): "
                       f"{', '.join(sids)}", source="garmin", id=gid)  # fmt: skip


def _walk(root: Path) -> Iterator[tuple[Path, list[str], list[str]]]:
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        yield Path(dirpath), dirnames, sorted(filenames)


def check_orphans(conn: sqlite3.Connection, data_dir: Path, report: Report, sources: list[str]) -> None:
    registered = {r[0] for r in conn.execute("SELECT rel_path FROM files WHERE status = 'done' AND rel_path IS NOT NULL")}
    if db.get_schema_version(conn) >= 4:
        registered |= {r[0] for r in conn.execute("SELECT rel_path FROM health_files")}
    for source in sources:
        root = data_dir / source
        if not root.is_dir():
            continue
        for dirpath, dirnames, filenames in _walk(root):
            rel_dir = dirpath.relative_to(data_dir).as_posix()
            if not dirnames and not filenames:
                report.add(INFO, "orphan.empty_dir", "carpeta vacía", source=source, path=rel_dir)
            for name in filenames:
                rel = f"{rel_dir}/{name}"
                path = dirpath / name
                if path.is_symlink():
                    report.add(WARNING, "orphan.symlink", "enlace simbólico: no lo crea trail-harvest", source=source, path=rel)
                elif name.startswith(".") and name.endswith(TMP_SUFFIX):
                    report.add(INFO, "orphan.tmp", "temporal de una escritura cortada: la próxima sync lo limpia",
                               source=source, path=rel)  # fmt: skip
                elif rel not in registered:
                    report.add(WARNING, "orphan.file", "fichero que no figura en la BD", source=source, path=rel)


def raw_game_ids(source: str, path: Path) -> list[str]:
    """Ids de las partidas de un fichero mensual en bruto. ``ValueError`` si no se entiende."""
    data = path.read_bytes()
    if source == "lichess":
        ids = []
        for n, line in enumerate(data.splitlines(), 1):
            if not line.strip():
                continue
            obj = json.loads(line)
            if not isinstance(obj, dict) or not obj.get("id"):
                raise ValueError(f"línea {n} sin id")
            ids.append(str(obj["id"]))
        return ids
    if source == "chesscom":
        from .collectors.chesscom.models import game_id_from_url

        obj = json.loads(data)
        games = obj.get("games") if isinstance(obj, dict) else None
        if not isinstance(games, list):
            raise ValueError("no tiene la lista games")
        ids = []
        for g in games:
            gid = game_id_from_url(g.get("url")) if isinstance(g, dict) else None
            if gid is None:
                raise ValueError("partida sin url reconocible")
            ids.append(gid)
        return ids
    if source == "fics":
        from .collectors.fics.models import ID_TAG

        ids = []
        for chunk in chess_common.split_pgn(data.decode("utf-8", errors="replace")):
            gid = chess_common.pgn_tags(chunk).get(ID_TAG, "")
            if not gid:
                raise ValueError(f"partida sin {ID_TAG}")
            ids.append(gid)
        return ids
    raise ValueError(f"fuente desconocida: {source}")


def fics_games(path: Path) -> dict[str, str]:
    """``id → PGN`` de un fichero mensual de FICS."""
    from .collectors.fics.models import ID_TAG

    chunks = chess_common.split_pgn(path.read_bytes().decode("utf-8", errors="replace"))
    return {chess_common.pgn_tags(c).get(ID_TAG, ""): c for c in chunks}


def check_chess(conn: sqlite3.Connection, data_dir: Path, report: Report, sources: list[str]) -> None:
    raw: dict[str, set[str] | None] = {}  # rel_path → ids (None si ilegible o falta)

    def ids_of(source: str, rel: str) -> set[str] | None:
        if rel not in raw:
            try:
                raw[rel] = set(raw_game_ids(source, data_dir / rel))
            except FileNotFoundError:
                raw[rel] = None
                report.add(ERROR, "chess.raw_missing", "falta el fichero mensual en bruto", source=source, path=rel)
            except (OSError, ValueError, UnicodeDecodeError) as e:
                raw[rel] = None
                report.add(ERROR, "chess.raw_unreadable", f"fichero en bruto ilegible: {e}", source=source, path=rel)
        return raw[rel]

    fics: dict[str, dict[str, str]] = {}  # rel_path → id → PGN

    marks, vals = _placeholders(sources)
    in_db: dict[str, set[str]] = defaultdict(set)
    rows = conn.execute(
        f"SELECT source, game_id, pgn, raw_path, json_extract(raw_json, '$.via') AS via FROM chess_games "
        f"WHERE source IN ({marks}) ORDER BY source, game_id",
        vals,
    )
    for row in rows:
        source, gid, rel = row["source"], row["game_id"], row["raw_path"]
        report.checked[f"games_{source}"] += 1
        in_db[source].add(gid)
        if not row["pgn"] or not row["pgn"].strip():
            report.add(WARNING, "chess.no_pgn", "partida sin PGN: no estará en chess.pgn", source=source, id=gid)
        if row["via"] == "gamebot":
            report.add(INFO, "chess.gamebot", "descargada por el respaldo GameBot (sin tiempos por jugada)", source=source, id=gid)
        if not rel:
            report.add(ERROR, "chess.no_raw_path", "partida sin fichero en bruto", source=source, id=gid)
            continue
        ids = ids_of(source, rel)
        if ids is not None and gid not in ids:
            report.add(ERROR, "chess.not_in_raw", "la partida no está en su fichero en bruto", source=source, id=gid, path=rel)
        elif ids is not None and source == "fics" and row["pgn"]:
            if rel not in fics:
                fics[rel] = fics_games(data_dir / rel)
            if fics[rel][gid] != row["pgn"].strip():
                report.add(WARNING, "chess.raw_differs", "la partida no es igual en su fichero en bruto y en la BD: "
                           "`fics sync --full` deja la de la BD", source=source, id=gid, path=rel)  # fmt: skip

    for source in sources:
        root = data_dir / CHESS_DIR / source
        if not root.is_dir():
            continue
        for dirpath, _, filenames in _walk(root):
            for name in filenames:
                path = dirpath / name
                rel = path.relative_to(data_dir).as_posix()
                if name.startswith(".") and name.endswith(TMP_SUFFIX):
                    report.add(INFO, "orphan.tmp", "temporal de una escritura cortada", source=source, path=rel)
                    continue
                if path.is_symlink():
                    report.add(WARNING, "orphan.symlink", "enlace simbólico: no lo crea trail-harvest", source=source, path=rel)
                    continue
                report.checked["chess_raw_files"] += 1
                ids = ids_of(source, rel)
                for gid in sorted((ids or set()) - in_db[source]):
                    report.add(WARNING, "chess.not_in_db", "partida del fichero en bruto que no está en la BD",
                               source=source, id=gid, path=rel)  # fmt: skip


def check_consolidated(conn: sqlite3.Connection, consolidate_dir: Path, data_dir: Path, report: Report) -> None:
    from .consolidate.chess import PGN_FILENAME, build_chess_pgn, count_games

    path = consolidate_dir / PGN_FILENAME
    shown = path.relative_to(data_dir).as_posix() if path.is_relative_to(data_dir) else str(path)
    expected = build_chess_pgn(conn)
    try:
        current = path.read_bytes()
    except FileNotFoundError:
        if expected.games:
            report.add(INFO, "consolidate.missing", "no existe: se genera con `consolidate`", path=shown)
        return
    if current == expected.data:
        return
    have = count_games(current)
    if have != expected.games:
        report.add(WARNING, "consolidate.count", f"tiene {have} partidas y la BD da {expected.games}: ejecuta "
                   "`consolidate` (si tiene más, revisa antes la BD: ver B-010)", path=shown)  # fmt: skip
    else:
        report.add(INFO, "consolidate.stale", "no coincide con la BD (mismo número de partidas): ejecuta `consolidate`",
                   path=shown)  # fmt: skip


# --------------------------------------------------------------------------- #
# Ejecución e informe
# --------------------------------------------------------------------------- #


def verify(
    data_dir: Path,
    *,
    sources: list[str] | None = None,
    quick: bool = False,
    full: bool = False,
    consolidate_dir: Path | None = None,
) -> Report:
    """Hace todas las comprobaciones y devuelve el informe. No escribe nada.

    ``VerifyError`` si no hay BD.
    """
    selected = list(sources) if sources else list(SOURCES)
    report = Report(str(data_dir), {"sources": selected, "quick": quick, "full": full})
    path = db.db_path(data_dir)
    if not path.is_file():
        raise VerifyError(f"no hay BD en {data_dir} ({db.DB_FILENAME})")

    if data_dir.stat().st_mode & 0o077:
        report.add(WARNING, "data_dir.permissions", "otros usuarios del equipo pueden entrar en la carpeta de datos "
                   f"(debería ser 700): chmod 700 {shlex.quote(str(data_dir))}")  # fmt: skip
    held = held_locks(data_dir)
    for lock in held:
        report.add(WARNING, "lock.held", "hay una ejecución en curso: lo que esté escribiendo puede salir como "
                   "fallo; repite la verificación cuando termine", path=lock.name)  # fmt: skip
    conn, immutable = open_readonly(path, writer_active=bool(held))
    if not immutable:
        report.add(INFO, "db.wal", "la BD tiene cambios en el -wal o una sync en curso: se lee en modo ro, que "
                   "puede actualizar el -shm (no los datos)")  # fmt: skip
    try:
        try:
            version = check_database(conn, report, full=full)
        except sqlite3.DatabaseError as e:
            report.add(ERROR, "db.open", f"no se puede leer la BD: {e}")
            return report
        if version is None:
            return report
        activity_sources = [s for s in selected if s in ACTIVITY_SOURCES]
        chess_sources = [s for s in selected if s in CHESS_SOURCES]
        if activity_sources:
            check_files(conn, data_dir, report, activity_sources, quick=quick)
            check_activities(conn, data_dir, report, activity_sources, version)
            if version >= 2 and "strava" in activity_sources:
                check_links(conn, data_dir, report)
            if version >= 4 and "garmin" in activity_sources:
                check_health(conn, data_dir, report, quick=quick)
            check_orphans(conn, data_dir, report, activity_sources)
        if chess_sources and version >= 3:
            check_chess(conn, data_dir, report, chess_sources)
            if consolidate_dir is not None and set(CHESS_SOURCES) <= set(selected):
                check_consolidated(conn, consolidate_dir, data_dir, report)
    except sqlite3.DatabaseError as e:
        report.add(ERROR, "db.open", f"error leyendo la BD: {e}")
    finally:
        conn.close()
    return report


def _label(f: Finding) -> str:
    who = " ".join(x for x in (f.source, f.id) if x)
    where = f" [{f.path}]" if f.path else ""
    return f"{who}{':' if who else ''} {f.message}{where}".strip()


def print_summary(report: Report, out: TextIO, *, verbose: bool) -> None:
    checked = report.checked
    out.write(f"Verificación de {report.data_dir}\n")
    parts = [f"esquema v{checked.get('schema_version', '?')}"]
    acts = sum(v for k, v in checked.items() if k.startswith("activities_"))
    games = sum(v for k, v in checked.items() if k.startswith("games_"))
    if acts:
        parts.append(f"{acts} actividades")
    if checked.get("files"):
        hashed = checked.get("files_hashed", 0)
        mib = checked.get("bytes_hashed", 0) / 1024**2
        parts.append(f"{checked['files']} ficheros" + (f" ({hashed} con sha256, {mib:.0f} MiB)" if hashed else " (sin sha256)"))
    if checked.get("links"):
        parts.append(f"{checked['links']} enlaces")
    if games:
        parts.append(f"{games} partidas")
    if checked.get("health_days"):
        parts.append(f"{checked['health_days']} días de salud")
    out.write("Revisado: " + ", ".join(parts) + "\n")
    groups: dict[tuple[str, str], list[Finding]] = defaultdict(list)
    for f in report.sorted_findings():
        groups[(f.level, f.check)].append(f)
    for level in LEVELS:
        items = [(check, fs) for (lv, check), fs in groups.items() if lv == level]
        if not items:
            continue
        out.write(f"\n{LEVEL_TEXT[level].capitalize()}:\n")
        for check, fs in items:
            out.write(f"  {check}: {len(fs)}\n")
            limit = None if verbose else (0 if level == EXPECTED else EXAMPLES)
            for f in fs[:limit]:
                out.write(f"    · {_label(f)}\n")
            if limit is not None and len(fs) > limit > 0:
                out.write(f"    … y {len(fs) - limit} más (todos con -v o --json)\n")
    totals = report.totals()
    out.write(
        f"\nTotal: {totals[ERROR]} errores, {totals[WARNING]} avisos, {totals[INFO]} de información, "
        f"{totals[EXPECTED]} esperados.\n"
    )
    if not totals[ERROR] and not totals[WARNING]:
        out.write("Todo correcto.\n")


def _resolve_report(data_dir: Path, report_path: Path) -> Path:
    path = report_path.expanduser()
    if not path.is_absolute():
        path = Path.cwd() / path
    resolved, base = path.resolve(), data_dir.resolve()
    if resolved == base or base in resolved.parents:
        raise VerifyError(f"el informe ({path}) no puede ir en la carpeta de datos: verify no escribe en ella")
    if path.is_dir():
        raise VerifyError(f"--report debe ser un fichero, no una carpeta: {path}")
    return path


STATE_FILE = Path("~/.local/state/trail-harvest/verify.json")


def _load_state() -> dict[str, str]:
    try:
        state = json.loads(STATE_FILE.expanduser().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return state if isinstance(state, dict) else {}


def _state_key(target: Path | str) -> str:
    return target if isinstance(target, str) else str(target.resolve())


def record_verified(target: Path | str, now: datetime | None = None) -> None:
    """Anota que se ha comprobado una carpeta de datos o una réplica (``s3://…``)."""
    stamp = (now or datetime.now(UTC)).strftime("%Y-%m-%dT%H:%M:%SZ")
    state = _load_state() | {_state_key(target): stamp}
    atomic_write_bytes(STATE_FILE.expanduser(), (json.dumps(state, ensure_ascii=False, indent=1) + "\n").encode(), mode=0o600)


def last_verified(target: Path | str) -> datetime | None:
    """Cuándo se comprobó todo por última vez esa carpeta o réplica; ``None`` si no consta."""
    try:
        return datetime.fromisoformat(_load_state()[_state_key(target)]).astimezone(UTC)
    except (KeyError, TypeError, ValueError):
        return None


def run_verify(
    data_dir: Path,
    *,
    sources: list[str] | None = None,
    quick: bool = False,
    full: bool = False,
    strict: bool = False,
    as_json: bool = False,
    report_path: Path | None = None,
    verbose: bool = False,
    consolidate_dir: Path | None = None,
    out: TextIO | None = None,
    err: TextIO | None = None,
) -> int:
    out = out or sys.stdout
    err = err or sys.stderr
    try:
        target = _resolve_report(data_dir, report_path) if report_path is not None else None
        report = verify(data_dir, sources=sources, quick=quick, full=full, consolidate_dir=consolidate_dir)
    except VerifyError as e:
        err.write(f"verify: {e}\n")
        return EXIT_USAGE
    except KeyboardInterrupt:
        err.write("verify: interrumpido\n")
        return EXIT_INTERRUPTED
    if not quick and not sources:  # con problemas también cuenta: ya se han visto
        try:
            record_verified(data_dir)
        except OSError as e:
            err.write(f"verify: no se ha podido anotar la fecha en {STATE_FILE}: {e}\n")
    doc = report.to_json()
    text = json.dumps(doc, ensure_ascii=False, indent=2) + "\n"
    if as_json:
        out.write(text)
    else:
        print_summary(report, out, verbose=verbose)
    if target is not None:
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_bytes(target, text.encode("utf-8"))
        except OSError as e:
            err.write(f"verify: no se ha podido escribir el informe en {target}: {e}\n")
            return EXIT_ITEMS_FAILED
        if not as_json:
            out.write(f"Informe: {target}\n")
    return report.exit_code(strict=strict)
