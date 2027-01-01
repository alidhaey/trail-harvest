"""``python -m trail_harvest backup`` (F-041): copia de seguridad consistente.

Copia, en un destino que se indica siempre de forma explícita (``--output``
o ``backup_dir`` en ``config.toml``):

- una **instantánea de la BD** con la Backup API de SQLite (coherente aunque
  haya una sync escribiendo en WAL), validada con ``integrity_check``,
  ``foreign_key_check``, versión del esquema y recuentos;
- un **espejo de los originales** (``garmin/``, ``strava/``, ``chess/`` y
  ``logs/``), incremental: solo copia lo nuevo o lo cambiado.

Destino::

    <backup_dir>/
    ├── snapshots/<AAAA-MM-DDTHHMMSSZ>/
    │   ├── trail-harvest.db
    │   ├── manifest.json
    │   └── SHA256SUMS            ← `sha256sum -c SHA256SUMS`
    ├── files/                    ← espejo, con su propio SHA256SUMS
    └── versions/<instantánea>/   ← lo que el espejo tenía antes de sustituirlo
                                    (salvo los logs, que solo crecen)

Garantías:

- Nunca escribe en la carpeta de datos (salvo su log en ``logs/``, como los
  demás comandos) ni en la BD, y no toca ``~/.config`` (los secretos).
- Nunca borra nada del destino: un fichero que desaparece de los datos se
  conserva en el espejo, y uno que cambia se mueve antes a ``versions/``.
- Un original registrado en ``files`` cuyo sha256 ya no coincide (posible
  corrupción) no se copia sobre la copia buena: se informa y el código es 1.
- La BD se copia antes de mirar los ficheros: lo que una sync añada después
  puede sobrar en el espejo, pero la BD no cita nada que no se haya mirado
  (B-015). Si falta algo que cita, o no se puede leer, se informa, se copia lo
  demás y el código es 1 (B-016, B-019).
- Al sustituir un fichero del espejo, primero se guarda la versión anterior y
  después se cambia de una vez: un disco lleno no deja el hueco (B-020).
- La instantánea se escribe en un temporal y se renombra al final: un corte
  o un disco lleno no dejan una instantánea a medias.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import secrets
import shutil
import sqlite3
import sys
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .common import db
from .common.fsutil import TMP_SUFFIX, AlreadyRunningError, RunLock, atomic_write_bytes, sha256_bytes
from .common.runner import EXIT_INTERRUPTED, EXIT_ITEMS_FAILED, EXIT_LOCKED, EXIT_OK, EXIT_USAGE
from .verify import fics_games, raw_game_ids

log = logging.getLogger("trail_harvest.backup")

MANIFEST_FORMAT = 1
MAX_MISSING = 3  # ficheros ausentes que se nombran uno a uno
SNAPSHOTS = "snapshots"
FILES = "files"
VERSIONS = "versions"
LOCK_FILENAME = ".lock"
SUMS_FILENAME = "SHA256SUMS"
MANIFEST_FILENAME = "manifest.json"
# Lo que se respalda de la carpeta de datos, además de la BD.
LOGS = "logs"
MIRROR_DIRS = ("garmin", "strava", "chess", LOGS)
# Lo que se deja fuera a propósito (nombre → motivo).
EXCLUDED = {
    "consolidate": "derivado: se regenera con consolidate",
}
# Margen sobre el espacio estimado: el sistema de ficheros redondea a bloques
# y hacen falta los metadatos de los directorios.
SPACE_MARGIN = 0.10
DIR_MODE = 0o700
FILE_MODE = 0o600


class BackupError(Exception):
    """El backup no se puede hacer (destino no válido, sin espacio…)."""


# --------------------------------------------------------------------------- #
# Disco físico
# --------------------------------------------------------------------------- #


def _existing(path: Path) -> Path:
    path = path.absolute()
    while not path.exists() and path != path.parent:
        path = path.parent
    return path


def physical_disks(path: Path) -> set[str] | None:
    """Discos físicos bajo ``path`` (atraviesa LVM, cifrado y particiones por
    ``/sys/dev/block``). ``None`` si no se puede saber (p. ej. un sistema de
    ficheros de red o virtual, o fuera de Linux)."""
    try:
        st = os.stat(_existing(path))
    except OSError:
        return None
    node = Path(f"/sys/dev/block/{os.major(st.st_dev)}:{os.minor(st.st_dev)}")
    if not node.exists():
        return None
    disks: set[str] = set()
    todo = [node.resolve()]
    while todo:
        current = todo.pop()
        slaves = sorted((current / "slaves").glob("*")) if (current / "slaves").is_dir() else []
        if slaves:
            todo += [s.resolve() for s in slaves]
        else:
            disks.add(current.parent.name if (current / "partition").exists() else current.name)
    return disks or None


def same_disk(a: Path, b: Path) -> tuple[bool | None, set[str] | None, set[str] | None]:
    da, dbs = physical_disks(a), physical_disks(b)
    if da is None or dbs is None:
        return None, da, dbs
    return bool(da & dbs), da, dbs


# --------------------------------------------------------------------------- #
# Plan
# --------------------------------------------------------------------------- #


@dataclass
class FileItem:
    rel: str  # relativo a data_dir, con '/'
    size: int
    sha256: str
    action: str  # 'copy' (nuevo) | 'replace' (cambió) | 'same' | 'corrupt' | 'unreadable'
    expected: str | None = None  # sha256 registrado en files, si lo hay


@dataclass
class Plan:
    items: list[FileItem] = field(default_factory=list)
    retained: list[str] = field(default_factory=list)  # en el espejo, ya no en los datos
    missing: list[str] = field(default_factory=list)  # los cita la BD y no están en los datos
    unreadable: dict[str, str] = field(default_factory=dict)  # fichero → motivo
    damaged: dict[str, str] = field(default_factory=dict)  # de ajedrez → qué le pasa (acción 'corrupt')
    skipped: list[str] = field(default_factory=list)  # enlaces simbólicos u otros
    excluded: dict[str, str] = field(default_factory=dict)

    def count(self, action: str) -> int:
        return sum(1 for i in self.items if i.action == action)

    def bytes_to_copy(self) -> int:
        return sum(i.size for i in self.items if i.action in ("copy", "replace"))


def resolve_output(data_dir: Path, output: Path | None) -> Path:
    """Destino del backup. ``BackupError`` si falta o pisaría los datos."""
    if output is None:
        raise BackupError(
            "falta el destino: indica --output DIR o backup_dir en el fichero de configuración. "
            "Para que proteja de verdad, que esté en otro disco (USB, NAS, otro equipo)."
        )
    out = output.expanduser().absolute()
    base = data_dir.expanduser().resolve()
    resolved = out.resolve()
    if resolved == base or base in resolved.parents:
        raise BackupError(f"el destino ({out}) no puede ser la carpeta de datos ni estar dentro de ella")
    return out


def _hash_file(path: Path) -> tuple[int, str]:
    h = hashlib.sha256()
    size = 0
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            size += len(chunk)
            h.update(chunk)
    return size, h.hexdigest()


def _walk(root: Path, skipped: list[str], base: Path) -> Iterator[Path]:
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        here = Path(dirpath)
        for name in [*dirnames]:
            if (here / name).is_symlink():
                skipped.append((here / name).relative_to(base).as_posix())
                dirnames.remove(name)
        for name in sorted(filenames):
            path = here / name
            if name.startswith(".") and name.endswith(TMP_SUFFIX):
                continue  # temporal de una escritura atómica a medias
            if path.is_symlink() or not path.is_file():
                skipped.append(path.relative_to(base).as_posix())
                continue
            yield path


def registered_hashes(conn: sqlite3.Connection) -> dict[str, str]:
    """``rel_path → sha256`` de los ficheros ``done`` registrados en ``files``."""
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'files'").fetchone():
        return {}
    rows = conn.execute("SELECT rel_path, sha256 FROM files WHERE status = 'done' AND rel_path IS NOT NULL")
    hashes = {r[0]: r[1] for r in rows if r[1]}
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'health_files'").fetchone():
        hashes.update((r[0], r[1]) for r in conn.execute("SELECT rel_path, sha256 FROM health_files"))
    return hashes


def cited_files(conn: sqlite3.Connection) -> set[str]:
    """Todo fichero que la BD da por guardado: los registrados y los mensuales de ajedrez."""
    cited = set(registered_hashes(conn))
    for table, column, where in (("files", "rel_path", "status = 'done'"), ("chess_games", "raw_path", "1")):
        if column in {r[1] for r in conn.execute(f'PRAGMA table_info("{table}")')}:
            rows = conn.execute(f"SELECT DISTINCT {column} FROM {table} WHERE {where} AND {column} IS NOT NULL")
            cited.update(r[0] for r in rows)
    return cited


def damaged_chess(conn: sqlite3.Connection, data_dir: Path) -> dict[str, str]:
    """Ficheros mensuales de ajedrez sin todas las partidas que les asigna la BD → qué les pasa (B-024).

    No tienen sha256 en la BD porque cambian con cada partida. ``sync`` escribe
    el fichero antes que la BD: con una BD leída antes que los ficheros, a uno
    sano nunca le falta ninguna. Los que no están o no se leen se informan aparte.
    """
    if not {"raw_path", "raw_json", "pgn"} <= {r[1] for r in conn.execute("PRAGMA table_info(chess_games)")}:
        return {}
    assigned: dict[tuple[str, str], dict[str, str | None]] = {}
    # Un PGN de FICS cortado conserva su id: se compara entero, como en verify.
    # Los de GameBot no: la web los sustituye después.
    rows = conn.execute(
        "SELECT source, raw_path, game_id, CASE WHEN source = 'fics' "
        "AND COALESCE(json_extract(raw_json, '$.via'), '') <> 'gamebot' THEN pgn END "
        "FROM chess_games WHERE raw_path IS NOT NULL ORDER BY raw_path"
    )
    for source, rel, game_id, pgn in rows:
        assigned.setdefault((source, rel), {})[game_id] = pgn
    damaged: dict[str, str] = {}
    for (source, rel), games in assigned.items():
        path = data_dir / rel
        try:
            lost = len(games.keys() - set(raw_game_ids(source, path)))
            if not lost and any(games.values()):
                found = fics_games(path)
                lost = sum(1 for gid, pgn in games.items() if pgn and found[gid] != pgn.strip())
        except OSError:
            continue
        except ValueError:
            damaged[rel] = "no se entiende su contenido"
            continue
        if lost:
            damaged[rel] = f"le faltan o no coinciden {lost} de las {len(games)} partidas que tiene en la BD"
    return damaged


def report_damaged(damaged: dict[str, str], in_copy: Callable[[str], bool], same: Callable[[str], bool]) -> None:
    for rel, why in list(damaged.items())[:MAX_MISSING]:
        if same(rel):
            where = "en la copia está igual: busca una versión anterior"
        elif in_copy(rel):
            where = "no se copia, y la copia conserva la versión anterior"
        else:
            where = "no se copia, y tampoco está en la copia"
        log.error("  ✗ %s: fichero de ajedrez dañado, %s; %s", rel, why, where)
    if len(damaged) > MAX_MISSING:
        log.error("  ✗ Hay %d ficheros de ajedrez dañados en total: mira `verify`", len(damaged))


def why_unreadable(e: OSError) -> str:
    return e.strerror or type(e).__name__


def report_missing(missing: list[str], copied: Callable[[str], bool], unreadable: dict[str, str] | None = None) -> None:
    """Un error por fichero que falta o no se lee (los primeros de cada clase) y otro con el resto."""
    broken = unreadable or {}
    for rel, why in list(broken.items())[:MAX_MISSING]:
        where = "la copia sí lo tiene" if copied(rel) else "y tampoco está en la copia"
        log.error("  ✗ %s: no se puede leer (%s); %s", rel, why, where)
    if len(broken) > MAX_MISSING:
        lost = sum(not copied(rel) for rel in broken)
        log.error(
            "  ✗ No se pueden leer %d ficheros en total (%d tampoco están en la copia): revisa el disco",
            len(broken),
            lost,
        )
    for rel in missing[:MAX_MISSING]:
        where = "la copia sí lo tiene: recupéralo de ella" if copied(rel) else "y tampoco está en la copia"
        log.error("  ✗ %s: la BD lo da por guardado y falta en la carpeta de datos; %s", rel, where)
    if len(missing) > MAX_MISSING:
        lost = sum(not copied(rel) for rel in missing)
        log.error("  ✗ Faltan %d ficheros en total (%d tampoco están en la copia): mira `verify`", len(missing), lost)


def make_plan(data_dir: Path, dest: Path, registered: dict[str, str], cited: set[str], damaged: dict[str, str]) -> Plan:
    plan = Plan(damaged=damaged)
    mirror = dest / FILES
    seen: set[str] = set()
    for entry in sorted(data_dir.iterdir()):
        name = entry.name
        if name in MIRROR_DIRS or name == db.DB_FILENAME:
            continue
        if name in EXCLUDED:
            plan.excluded[name] = EXCLUDED[name]
        elif name.startswith(".lock") or name.endswith(("-wal", "-shm")) or name.endswith(TMP_SUFFIX):
            plan.excluded[name] = "temporal (lock o fichero de trabajo de SQLite)"
        elif ".bak" in name:
            plan.excluded[name] = "copia manual en la carpeta de datos (no es un original)"
        else:
            plan.excluded[name] = "desconocido: no se respalda"
    for top in MIRROR_DIRS:
        root = data_dir / top
        if not root.is_dir() or root.is_symlink():
            continue
        for path in _walk(root, plan.skipped, data_dir):
            rel = path.relative_to(data_dir).as_posix()
            seen.add(rel)
            try:
                size, digest = _hash_file(path)
            except OSError as e:  # un fichero dañado no deja sin copia a los demás (B-019)
                plan.unreadable[rel] = why_unreadable(e)
                plan.items.append(FileItem(rel, 0, "", "unreadable"))
                continue
            expected = registered.get(rel)
            target = mirror / rel
            if rel in damaged or (expected is not None and expected != digest):
                action = "corrupt"
            elif not target.exists():
                action = "copy"
            elif target.stat().st_size == size and _hash_file(target)[1] == digest:
                action = "same"
            else:
                action = "replace"
            plan.items.append(FileItem(rel, size, digest, action, expected))
    if mirror.is_dir():
        for path in _walk(mirror, [], mirror):
            rel = path.relative_to(mirror).as_posix()
            if rel != SUMS_FILENAME and rel not in seen:
                plan.retained.append(rel)
    plan.missing = sorted(cited - seen)
    return plan


# --------------------------------------------------------------------------- #
# Instantánea de la BD
# --------------------------------------------------------------------------- #


def table_counts(conn: sqlite3.Connection) -> dict[str, dict[str, int]]:
    """Filas por tabla (y por ``source`` si la tabla la tiene)."""
    counts: dict[str, dict[str, int]] = {}
    tables = [
        r[0]
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        )
    ]
    for table in tables:
        columns = {r[1] for r in conn.execute(f'PRAGMA table_info("{table}")')}
        if "source" in columns:
            rows = conn.execute(f'SELECT source, COUNT(*) FROM "{table}" GROUP BY source ORDER BY source')
            counts[table] = {str(s): int(n) for s, n in rows}
        else:
            counts[table] = {"*": int(conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0])}
    return counts


def _db_state(source: Path) -> tuple[bool, int, int]:
    st = source.stat()
    return Path(f"{source}-wal").exists(), st.st_size, st.st_mtime_ns


def _copy_db(uri: str, target: Path) -> None:
    src = sqlite3.connect(uri, uri=True)
    try:
        target.unlink(missing_ok=True)
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, FILE_MODE)
        os.close(fd)
        dst = sqlite3.connect(target)
        try:
            src.backup(dst)
            dst.execute("PRAGMA journal_mode=DELETE")  # la copia, autónoma: sin -wal
        finally:
            dst.close()
    finally:
        src.close()


def snapshot_db(source: Path, target: Path) -> None:
    """Copia la BD con la Backup API, sin escribir nada junto a ella.

    Sin ``-wal`` no hay ningún escritor activo: se copia en modo
    ``immutable`` (no crea ``-wal``/``-shm``) y se comprueba al terminar que
    sigue sin ``-wal`` y que la BD no ha cambiado; el fichero principal solo
    cambia al volcar un WAL. Si algo cambió (una sync empezó a mitad), o si ya
    había ``-wal``, se copia con ``mode=ro`` normal, que toma una instantánea
    coherente con los bloqueos de SQLite.
    """
    before = _db_state(source)
    if not before[0]:
        _copy_db(f"file:{source}?mode=ro&immutable=1", target)
        if _db_state(source) == before:
            _fsync_file(target)
            return
        log.info("La BD cambió durante la copia (una sync en marcha): se repite con bloqueos")
    _copy_db(f"file:{source}?mode=ro", target)
    _fsync_file(target)


def _fsync_file(path: Path) -> None:
    with path.open("rb") as fh:
        os.fsync(fh.fileno())


def validate_db(path: Path) -> tuple[int, dict[str, dict[str, int]]]:
    """``(versión del esquema, recuentos)``; ``BackupError`` si la copia no es válida."""
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        result = conn.execute("PRAGMA integrity_check").fetchall()
        if [r[0] for r in result] != ["ok"]:
            raise BackupError(f"la copia de la BD no pasa integrity_check: {result[:5]}")
        fk = conn.execute("PRAGMA foreign_key_check").fetchall()
        if fk:
            raise BackupError(f"la copia de la BD tiene {len(fk)} referencias rotas (foreign_key_check)")
        return db.get_schema_version(conn), table_counts(conn)
    finally:
        conn.close()


# --------------------------------------------------------------------------- #
# Ejecución
# --------------------------------------------------------------------------- #


def software_version() -> str:
    from importlib.metadata import PackageNotFoundError, version

    try:
        return version("trail-harvest")
    except PackageNotFoundError:
        return "desconocida"


def _stamp() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H%M%SZ")


def _mkdir(path: Path) -> None:
    path.mkdir(mode=DIR_MODE, parents=True, exist_ok=True)


def _free_bytes(path: Path) -> int:
    return shutil.disk_usage(_existing(path)).free


def _human(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


def _sums(entries: list[tuple[str, str]]) -> bytes:
    return "".join(f"{digest}  {rel}\n" for rel, digest in sorted(entries)).encode()


@dataclass
class BackupResult:
    snapshot: Path | None = None
    plan: Plan | None = None
    errors: list[str] = field(default_factory=list)


def _report_disk(data_dir: Path, dest: Path) -> dict[str, Any]:
    same, d_data, d_dest = same_disk(data_dir, dest)
    if same is None:
        log.warning(
            "Aviso: no se ha podido saber si el destino está en el mismo disco físico que los datos "
            "(p. ej. es un sistema de ficheros de red). Para que proteja de un fallo del disco, "
            "tiene que estar en otro dispositivo."
        )
    elif same:
        log.warning(
            "Aviso: el destino está en el MISMO disco físico que los datos (%s). Protege de borrados "
            "y corrupción, pero no de un fallo del disco: usa otro dispositivo (USB, NAS, otro equipo).",
            ", ".join(sorted(d_data or ())),
        )
    else:
        log.info("Destino en otro disco físico (%s; datos en %s).", ", ".join(sorted(d_dest or ())), ", ".join(sorted(d_data or ())))
    return {"same_disk": same, "data": sorted(d_data or []), "destination": sorted(d_dest or [])}


def _log_plan(plan: Plan, db_size: int, dest: Path) -> None:
    log.info(
        "Originales: %d nuevos, %d cambiados, %d sin cambios (%s a copiar, más la BD: %s)",
        plan.count("copy"),
        plan.count("replace"),
        plan.count("same"),
        _human(plan.bytes_to_copy()),
        _human(db_size),
    )
    for item in plan.items:
        if item.action == "corrupt" and item.rel not in plan.damaged:
            log.error(
                "  ✗ %s: su sha256 ya no coincide con el registrado en la BD (posible corrupción); "
                "no se copia sobre la copia anterior",
                item.rel,
            )
        elif item.action == "replace" and not item.rel.startswith(f"{LOGS}/"):
            log.info("  ~ %s: ha cambiado; la versión anterior del espejo pasa a %s/", item.rel, VERSIONS)
        elif item.action == "copy":
            log.debug("  + %s", item.rel)
    mirror = dest / FILES
    digests = {i.rel: i.sha256 for i in plan.items}
    report_damaged(
        plan.damaged,
        lambda rel: (mirror / rel).is_file(),
        lambda rel: (mirror / rel).is_file() and _hash_file(mirror / rel)[1] == digests.get(rel),
    )
    report_missing(plan.missing, lambda rel: (mirror / rel).is_file(), plan.unreadable)
    if plan.retained:
        log.info("En el espejo y ya no en los datos (se conservan): %d", len(plan.retained))
        for rel in plan.retained:
            log.debug("  = %s", rel)
    for rel in plan.skipped:
        log.warning("  Se salta (enlace simbólico o fichero especial): %s", rel)
    for name, why in plan.excluded.items():
        log.debug("  Excluido: %s (%s)", name, why)
    unknown = [n for n, why in plan.excluded.items() if why.startswith("desconocido")]
    if unknown:
        log.warning("En la carpeta de datos hay elementos que no se respaldan: %s", ", ".join(unknown))


def run_backup(data_dir: Path, output: Path | None, *, dry_run: bool = False) -> int:
    path = db.db_path(data_dir)
    if not path.is_file():
        log.error("No hay BD en %s: no hay nada que respaldar", path)
        return EXIT_USAGE
    try:
        dest = resolve_output(data_dir, output)
    except BackupError as e:
        log.error("%s", e)
        return EXIT_USAGE
    log.info("backup%s: %s → %s", " --dry-run" if dry_run else "", data_dir, dest)
    disk = _report_disk(data_dir, dest)
    try:
        if dry_run:
            return _dry_run(data_dir, dest, path)
        _mkdir(dest)
        with RunLock(dest / LOCK_FILENAME):
            result = _run(data_dir, dest, path, disk)
    except AlreadyRunningError as e:
        log.error("%s", e)
        return EXIT_LOCKED
    except KeyboardInterrupt:
        log.warning("Interrumpido: no se ha creado ninguna instantánea nueva (el espejo queda coherente).")
        return EXIT_INTERRUPTED
    except (BackupError, OSError, sqlite3.Error) as e:
        log.error("El backup no se ha completado: %s", e)
        return EXIT_ITEMS_FAILED
    if result.errors:
        log.error("Instantánea %s creada, con %d problema(s): ver arriba", result.snapshot, len(result.errors))
        return EXIT_ITEMS_FAILED
    log.info("Instantánea creada: %s", result.snapshot)
    return EXIT_OK


def _readonly_plan(data_dir: Path, dest: Path, path: Path) -> Plan:
    """Plan según la BD de ``path``: la instantánea o, en dry-run, la de los datos."""
    conn = db.connect(path, readonly=True)
    try:
        registered, cited, damaged = registered_hashes(conn), cited_files(conn), damaged_chess(conn, data_dir)
    finally:
        conn.close()
    return make_plan(data_dir, dest, registered, cited, damaged)


def _dry_run(data_dir: Path, dest: Path, path: Path) -> int:
    plan = _readonly_plan(data_dir, dest, path)
    db_size = path.stat().st_size
    _log_plan(plan, db_size, dest)
    needed = int((plan.bytes_to_copy() + db_size) * (1 + SPACE_MARGIN))
    log.info("Espacio necesario: ~%s · libre en el destino: %s", _human(needed), _human(_free_bytes(dest)))
    log.info("[dry-run] No se ha escrito nada.")
    return EXIT_ITEMS_FAILED if plan.count("corrupt") or plan.missing or plan.unreadable else EXIT_OK


def _check_space(dest: Path, size: int) -> None:
    needed, free = int(size * (1 + SPACE_MARGIN)), _free_bytes(dest)
    if needed > free:
        raise BackupError(f"no hay espacio en el destino: hacen falta ~{_human(needed)} y hay {_human(free)}")


def _run(data_dir: Path, dest: Path, path: Path, disk: dict[str, Any]) -> BackupResult:
    result = BackupResult()
    _check_space(dest, path.stat().st_size)

    snapshots = dest / SNAPSHOTS
    _mkdir(snapshots)
    stamp = base = _stamp()
    n = 1
    while (snapshots / stamp).exists() or (dest / VERSIONS / stamp).exists():
        n += 1
        stamp = f"{base}-{n}"
    tmp = snapshots / f".tmp-{stamp}-{secrets.token_hex(4)}"
    tmp.mkdir(mode=DIR_MODE)
    try:
        snap_db = tmp / db.DB_FILENAME
        snapshot_db(path, snap_db)
        schema, counts = validate_db(snap_db)
        db_size_copy, db_sha = _hash_file(snap_db)

        # Los ficheros, después de la instantánea y según ella (B-015).
        plan = _readonly_plan(data_dir, dest, snap_db)
        result.plan = plan
        _log_plan(plan, db_size_copy, dest)
        _check_space(dest, plan.bytes_to_copy())
        result.errors += [f"{rel}: falta en la carpeta de datos" for rel in plan.missing]
        result.errors += [f"{rel}: no se puede leer ({why})" for rel, why in plan.unreadable.items()]

        mirror = dest / FILES
        _mkdir(mirror)
        copied, replaced = [], []
        for item in plan.items:
            if item.action == "corrupt":
                result.errors.append(f"{item.rel}: {plan.damaged.get(item.rel, 'sha256 distinto del registrado')}")
                continue
            if item.action in ("same", "unreadable"):
                continue
            # Lo que se lee ahora es un fichero entero (sync escribe de forma
            # atómica; un log solo crece). Si cambió desde el plan, vale el
            # contenido nuevo, salvo un original registrado que no coincida.
            try:
                data = (data_dir / item.rel).read_bytes()
            except OSError as e:
                plan.unreadable[item.rel] = why_unreadable(e)
                result.errors.append(f"{item.rel}: no se puede leer ({why_unreadable(e)})")
                log.error("  ✗ %s: no se puede leer (%s); no se copia", item.rel, why_unreadable(e))
                continue
            digest = sha256_bytes(data)
            if item.expected is not None and digest != item.expected:
                result.errors.append(f"{item.rel}: sha256 distinto del registrado")
                log.error("  ✗ %s: su sha256 ya no coincide con el registrado; no se copia", item.rel)
                continue
            item.sha256, item.size = digest, len(data)
            target = mirror / item.rel
            _mkdir(target.parent)
            if item.action == "replace" and target.exists() and not item.rel.startswith(f"{LOGS}/"):
                # Se copia en vez de moverse: el espejo nunca se queda sin el
                # fichero, aunque el disco se llene al escribir el nuevo (B-020).
                old = dest / VERSIONS / stamp / item.rel
                _mkdir(old.parent)
                atomic_write_bytes(old, target.read_bytes(), mode=FILE_MODE)
                replaced.append(item.rel)
            atomic_write_bytes(target, data, mode=FILE_MODE)
            copied.append(item.rel)

        # SHA256SUMS del espejo tal como queda: lo copiado y lo que no cambió,
        # con el hash ya calculado; lo demás (corrupto en los datos, cambiado
        # durante el backup o ya no en los datos) conserva la copia anterior.
        copied_set = set(copied)
        mirror_sums: list[tuple[str, str]] = []
        for item in plan.items:
            if item.action == "same" or item.rel in copied_set:
                mirror_sums.append((item.rel, item.sha256))
            elif (mirror / item.rel).is_file():
                mirror_sums.append((item.rel, _hash_file(mirror / item.rel)[1]))
        mirror_sums += [(rel, _hash_file(mirror / rel)[1]) for rel in plan.retained]
        atomic_write_bytes(mirror / SUMS_FILENAME, _sums(mirror_sums), mode=FILE_MODE)

        manifest = {
            "format": MANIFEST_FORMAT,
            "created_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "software_version": software_version(),
            "python_version": sys.version.split()[0],
            "sqlite_version": sqlite3.sqlite_version,
            "data_dir": str(data_dir),
            "database": {
                "file": db.DB_FILENAME,
                "schema_version": schema,
                "size_bytes": db_size_copy,
                "sha256": db_sha,
                "counts": counts,
            },
            "files": {
                "mirror": FILES,
                "dirs": list(MIRROR_DIRS),
                "total": len(plan.items),
                "copied": len([r for r in copied if r not in replaced]),
                "replaced": replaced,
                "unchanged": plan.count("same"),
                "retained_not_in_data": plan.retained,
                "corrupt": [i.rel for i in plan.items if i.action == "corrupt"],
                "missing": plan.missing,
                "unreadable": sorted(plan.unreadable),
                "skipped": plan.skipped,
            },
            "excluded": plan.excluded,
            "disk": disk,
            "errors": result.errors,
        }
        manifest_bytes = (json.dumps(manifest, indent=2, ensure_ascii=False, sort_keys=True) + "\n").encode()
        atomic_write_bytes(tmp / MANIFEST_FILENAME, manifest_bytes, mode=FILE_MODE)
        atomic_write_bytes(
            tmp / SUMS_FILENAME,
            _sums([(db.DB_FILENAME, db_sha), (MANIFEST_FILENAME, sha256_bytes(manifest_bytes))]),
            mode=FILE_MODE,
        )
        final = snapshots / stamp
        os.replace(tmp, final)
        with contextlib.suppress(OSError):
            fd = os.open(snapshots, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    result.snapshot = final
    log.info(
        "BD: esquema v%d, %s, validada · originales: %d copiados (%d sustituidos), %d sin cambios",
        schema,
        _human(db_size_copy),
        len(copied),
        len(replaced),
        plan.count("same"),
    )
    return result
