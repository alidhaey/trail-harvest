"""``python -m trail_harvest s3`` (F-051): réplica incremental en un bucket S3.

Contenido del bucket (``bucket`` y ``prefix`` de la sección ``[s3]``)::

    <prefix>/
    ├── files/…            ← garmin/, strava/, chess/, logs/ y consolidate/
    ├── trail-harvest.db   ← instantánea validada de la BD
    └── index.json         ← tamaño, sha256 y ETag de lo subido, y recuentos de la BD

Garantías:

- Solo lee la carpeta de datos (salvo su log) y nunca borra nada del bucket.
- Un original cuyo sha256 ya no coincide con el registrado en la BD no se
  sube sobre la copia buena: se informa y el código es 1.
- Tampoco un fichero de ajedrez al que le faltan partidas de la BD (B-024).
- S3 comprueba el sha256 de cada subida, y la BD va la última: si se corta, la
  que hay en el bucket solo cita ficheros ya subidos. Se copia antes de mirar los
  ficheros, así que lo que añada una sync mientras tanto no la descuadra (B-015).
- Si falta en los datos un fichero que cita la BD, o no se puede leer, se
  informa y el código es 1 (B-016, B-019). La BD y lo demás se suben igual, así
  que la BD puede citar ese fichero sin que esté en el bucket: lo contrario
  dejaría sin copia todo lo nuevo hasta arreglarlo.
- Una BD con menos datos que la del bucket (vacía, equivocada o de una copia
  antigua) no la sustituye, ni se sustituye ningún fichero ya subido: solo se
  suben los nuevos y el código es 1, salvo con ``--allow-shrink`` (B-013).
- Si un objeto ya no es el que se subió (otro tamaño u otro ETag, que vienen en
  el listado), se avisa una vez y se vuelve a subir (F-056). Los logs no avisan.
- Si se corta, la siguiente ejecución sigue con lo que falte.

``s3 --verify`` (F-056) lo descarga todo, sin subir nada, y comprueba el sha256
de cada fichero y que la BD es válida y tiene todo lo que cita.

Las credenciales son las normales de AWS (``~/.aws``, entorno o role): aquí
no se guarda ninguna. ``boto3`` es opcional y solo se importa al usarlo.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import sqlite3
import tempfile
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NamedTuple, Protocol

from .backup import (
    LOGS,
    MIRROR_DIRS,
    BackupError,
    _hash_file,
    _human,
    _walk,
    cited_files,
    damaged_chess,
    registered_hashes,
    report_damaged,
    report_missing,
    snapshot_db,
    table_counts,
    validate_db,
    why_unreadable,
)
from .common import db
from .common.fsutil import AlreadyRunningError, RunLock, sha256_bytes
from .common.runner import EXIT_INTERRUPTED, EXIT_ITEMS_FAILED, EXIT_LOCKED, EXIT_OK, EXIT_USAGE
from .config import S3Config

log = logging.getLogger("trail_harvest.s3")

INDEX_FORMAT = 1
INDEX_KEY = "index.json"
FILES = "files"
CONSOLIDATE = "consolidate"
LOGS_PREFIX = f"{FILES}/{LOGS}/"
MAX_READ_ERRORS = 5  # en ``--verify``: a partir de ahí, se para
WORKERS = 8
# Tablas que pueden bajar en un uso normal: ``files`` al volver a descargar una
# actividad, y el estado de ``sync``. En el resto nunca se borra sin reponer.
MAY_SHRINK = {"files", "sync_runs", "sync_state"}
MAX_LOSSES = 4  # las que se nombran en el error (y en el aviso)

Counts = dict[str, dict[str, int]]  # tabla → fuente (o ``*``) → filas
# Fuera de la carpeta de datos: allí, verify y status lo tomarían por una sync en marcha.
LOCK_FILE = Path("~/.cache/trail-harvest/s3.lock")


class S3Error(Exception):
    """La réplica no se puede hacer o completar."""


class Remote(NamedTuple):
    """Un objeto del bucket, según el listado."""

    size: int
    etag: str = ""  # cambia si se sustituye el objeto; el MD5, si el bucket usa el cifrado normal


class Store(Protocol):
    """Lo que la réplica necesita del bucket. Las claves son relativas al prefijo."""

    def list(self) -> dict[str, Remote]: ...
    def get(self, key: str) -> bytes: ...
    def put(self, key: str, data: bytes, sha256: str) -> str: ...  # devuelve el ETag
    def versioned(self) -> bool | None: ...


def _etag(response: Any) -> str:
    return str(response.get("ETag", "")).strip('"')


class BotoStore:
    """``Store`` sobre boto3."""

    def __init__(self, config: S3Config, client: Any = None) -> None:
        try:
            import boto3
            from botocore.config import Config as BotoConfig
            from botocore.exceptions import BotoCoreError, ClientError
        except ImportError:
            raise S3Error("falta boto3: instálalo con `.venv/bin/pip install -e '.[s3]'`") from None
        self._errors = (BotoCoreError, ClientError)
        self._bucket = config.bucket
        self._prefix = f"{config.prefix}/" if config.prefix else ""
        try:
            self._client = client or boto3.Session(profile_name=config.profile, region_name=config.region).client(
                "s3",
                config=BotoConfig(retries={"mode": "standard", "max_attempts": 5}, max_pool_connections=WORKERS),
            )
        except self._errors as e:
            raise S3Error(f"AWS: {e}") from e

    def list(self) -> dict[str, Remote]:
        found: dict[str, Remote] = {}
        try:
            for page in self._client.get_paginator("list_objects_v2").paginate(Bucket=self._bucket, Prefix=self._prefix):
                for obj in page.get("Contents", []):
                    found[obj["Key"][len(self._prefix) :]] = Remote(obj["Size"], _etag(obj))
        except self._errors as e:
            raise S3Error(f"no se puede listar s3://{self._bucket}/{self._prefix}: {e}") from e
        return found

    def get(self, key: str) -> bytes:
        try:
            body: bytes = self._client.get_object(Bucket=self._bucket, Key=self._prefix + key)["Body"].read()
        except self._errors as e:
            raise S3Error(f"no se puede leer {key}: {e}") from e
        return body

    def put(self, key: str, data: bytes, sha256: str) -> str:
        checksum = base64.b64encode(bytes.fromhex(sha256)).decode()
        try:
            response = self._client.put_object(Bucket=self._bucket, Key=self._prefix + key, Body=data, ChecksumSHA256=checksum)
        except self._errors as e:
            raise S3Error(f"no se puede subir {key}: {e}") from e
        return _etag(response)

    def versioned(self) -> bool | None:
        try:
            return bool(self._client.get_bucket_versioning(Bucket=self._bucket).get("Status") == "Enabled")
        except self._errors:
            return None  # sin permiso para saberlo


@dataclass
class Item:
    key: str
    path: Path
    size: int
    sha256: str
    expected: str | None  # sha256 registrado en la BD, si lo hay


@dataclass
class Plan:
    upload: list[Item] = field(default_factory=list)
    same: int = 0
    corrupt: list[str] = field(default_factory=list)
    damaged: dict[str, str] = field(default_factory=dict)  # de ajedrez → qué le pasa
    damaged_same: set[str] = field(default_factory=set)  # de ellos, los que están igual en el bucket
    missing: list[str] = field(default_factory=list)  # los cita la BD y no están en los datos
    unreadable: dict[str, str] = field(default_factory=dict)  # fichero → motivo


@dataclass
class Index:
    """Lo que dice ``index.json``, comparado con el listado del bucket."""

    entries: dict[str, dict[str, Any]] = field(default_factory=dict)  # tal cual, de lo que sigue en el bucket
    known: dict[str, str] = field(default_factory=dict)  # clave → sha256, de lo que no ha cambiado
    altered: list[str] = field(default_factory=list)  # lo que ya no es lo que se subió
    counts: Counts | None = None  # recuentos de la BD subida


def _entry(size: int, sha256: str, etag: str) -> dict[str, Any]:
    return {"size": size, "sha256": sha256} | ({"etag": etag} if etag else {})


def _load_index(store: Store) -> dict[str, Any]:
    """``ValueError`` si no se entiende."""
    index = json.loads(store.get(INDEX_KEY))
    try:
        for entry in index["files"].values():
            entry["size"], entry["sha256"]
    except (KeyError, TypeError, AttributeError) as e:
        raise ValueError("formato desconocido") from e
    return dict(index)


def read_index(store: Store, remote: dict[str, Remote]) -> Index:
    if INDEX_KEY not in remote:
        return Index()
    try:
        raw = _load_index(store)
    except ValueError:
        log.warning("El índice del bucket (%s) es ilegible: se vuelve a subir todo", INDEX_KEY)
        return Index()
    index = Index({k: e for k, e in raw["files"].items() if k in remote})
    for key, entry in index.entries.items():
        now, etag = remote[key], entry.get("etag")  # los índices anteriores a F-056 no lo tienen
        if now.size == entry["size"] and (not etag or not now.etag or etag == now.etag):
            index.known[key] = entry["sha256"]
        else:
            index.altered.append(key)
    try:
        index.counts = {t: {s: int(n) for s, n in by.items()} for t, by in raw["db_counts"].items()}
    except (ValueError, KeyError, TypeError, AttributeError):
        index.counts = None
    return index


def _same_content(data: bytes, now: Remote) -> bool:
    return hashlib.md5(data, usedforsecurity=False).hexdigest() == now.etag


def remote_counts(store: Store) -> Counts | None:
    """Recuentos de la BD del bucket, descargándola en memoria. ``None`` si no es legible."""
    log.info("El índice no tiene los recuentos de la BD: se leen de la que hay en el bucket")
    data = store.get(db.DB_FILENAME)
    conn = sqlite3.connect(":memory:")
    try:
        conn.deserialize(data)
        return table_counts(conn)
    except sqlite3.Error as e:
        log.warning("La BD del bucket no es legible (%s): no se puede comparar con ella", e)
        return None
    finally:
        conn.close()


def find_losses(old: Counts, new: Counts) -> list[str]:
    """Lo que tiene menos filas que antes: ``tabla (fuente): antes → ahora``."""
    losses = []
    for table, by_source in sorted(old.items()):
        if table in MAY_SHRINK:
            continue
        for source, before in sorted(by_source.items()):
            now = new.get(table, {}).get(source, 0)
            if now < before:
                losses.append(f"{table}{'' if source == '*' else f' ({source})'}: {before} → {now}")
    return losses


def _report_losses(losses: list[str], *, allowed: bool) -> None:
    text = "; ".join(losses[:MAX_LOSSES]) + (f"; y {len(losses) - MAX_LOSSES} más" if len(losses) > MAX_LOSSES else "")
    if allowed:
        log.warning("La BD tiene menos datos que la del bucket y se acepta (--allow-shrink): %s", text)
        return
    log.error("La BD tiene menos datos que la del bucket: %s", text)
    log.error(
        "No se sustituye la BD ni ningún fichero ya subido. ¿BD vacía, equivocada o de una copia antigua? "
        "Si la reducción es legítima, lanza s3 con --allow-shrink"
    )


def make_plan(
    data_dir: Path,
    consolidate_dir: Path | None,
    registered: dict[str, str],
    known: dict[str, str],
    cited: set[str],
    damaged: dict[str, str],
) -> Plan:
    plan = Plan(damaged=damaged)
    seen: set[str] = set()
    roots = [(name, data_dir / name) for name in MIRROR_DIRS]
    if consolidate_dir is not None:
        roots.append((CONSOLIDATE, consolidate_dir))  # puede estar fuera de los datos
    skipped: list[str] = []
    for name, root in roots:
        if not root.is_dir() or root.is_symlink():
            continue
        for path in _walk(root, skipped, root):
            rel = f"{name}/{path.relative_to(root).as_posix()}"
            key = f"{FILES}/{rel}"
            seen.add(rel)
            try:
                size, digest = _hash_file(path)
            except OSError as e:  # un fichero dañado no deja sin copia a los demás (B-019)
                plan.unreadable[rel] = why_unreadable(e)
                continue
            expected = registered.get(rel)
            if expected is not None and expected != digest:
                plan.corrupt.append(rel)
            elif rel in damaged:
                if known.get(key) == digest:
                    plan.damaged_same.add(rel)
            elif known.get(key) == digest:
                plan.same += 1
            else:
                plan.upload.append(Item(key, path, size, digest, expected))
    for rel in skipped:
        log.warning("  Se salta (enlace simbólico o fichero especial): %s", rel)
    plan.missing = sorted(cited - seen)
    return plan


def _upload(store: Store, item: Item) -> dict[str, Any]:
    # Lo que se lee ahora es un fichero entero (las escrituras son atómicas y
    # los logs solo crecen), pero puede haber cambiado desde el plan.
    data = item.path.read_bytes()
    digest = sha256_bytes(data)
    if item.expected is not None and digest != item.expected:
        raise OSError("su sha256 ya no coincide con el registrado")
    return _entry(len(data), digest, store.put(item.key, data, digest))


def _upload_all(store: Store, items: list[Item], done: dict[str, dict[str, Any]]) -> list[str]:
    """Sube en paralelo y anota en ``done``. Un fichero ilegible no para el resto; un error de S3, sí."""
    errors: list[str] = []
    pool = ThreadPoolExecutor(max_workers=WORKERS)
    try:
        futures = {pool.submit(_upload, store, item): item for item in items}
        for n, future in enumerate(as_completed(futures), 1):
            item = futures[future]
            try:
                done[item.key] = future.result()
            except OSError as e:
                log.error("  ✗ %s: %s", item.key, e)
                errors.append(item.key)
                continue
            log.debug("  + %s", item.key)
            if n % 500 == 0:
                log.info("  %d de %d ficheros", n, len(items))
    finally:
        pool.shutdown(wait=True, cancel_futures=True)
    return errors


def _adopt_uploaded(
    index: Index, plan: Plan, remote: dict[str, Remote], done: dict[str, dict[str, Any]], db_bytes: bytes
) -> None:
    """Lo que el índice no reconoce, pero es lo mismo que hay en este equipo: se subió y no dio tiempo a anotarlo."""
    altered = set(index.altered)
    for item in [i for i in plan.upload if i.key in altered]:
        try:
            data = item.path.read_bytes()
        except OSError:
            continue  # ya lo dirá la subida
        if _same_content(data, remote[item.key]):
            done[item.key] = _entry(len(data), sha256_bytes(data), remote[item.key].etag)
            plan.upload.remove(item)
            index.altered.remove(item.key)
    if db.DB_FILENAME in altered and db_bytes and _same_content(db_bytes, remote[db.DB_FILENAME]):
        sha = index.known[db.DB_FILENAME] = sha256_bytes(db_bytes)
        done[db.DB_FILENAME] = _entry(len(db_bytes), sha, remote[db.DB_FILENAME].etag)
        index.altered.remove(db.DB_FILENAME)


def _report_altered(index: Index, remote: dict[str, Remote], to_upload: set[str]) -> int:
    """Nombra lo que ha cambiado en el bucket desde fuera. Una vez por cambio, y nunca los logs (F-056)."""
    new = [
        k
        for k in index.altered
        if not k.startswith(LOGS_PREFIX) and index.entries[k].get("notified") != remote[k].etag
    ]
    for key in new:
        log.error(
            "  ✗ %s: en el bucket ya no está lo que se subió (cambiado desde fuera); %s",
            key,
            "se vuelve a subir" if key in to_upload else "ahora no se puede volver a subir",
        )
    return len(new)


def run_s3(
    data_dir: Path,
    config: S3Config,
    *,
    consolidate_dir: Path | None = None,
    dry_run: bool = False,
    allow_shrink: bool = False,
    store: Store | None = None,
) -> int:
    if not db.db_path(data_dir).is_file():
        log.error("No hay BD en %s: no hay nada que replicar", db.db_path(data_dir))
        return EXIT_USAGE
    log.info("s3%s: %s → s3://%s/%s", " --dry-run" if dry_run else "", data_dir, config.bucket, config.prefix)
    try:
        store = store or BotoStore(config)
        if dry_run:
            return _replicate(data_dir, consolidate_dir, store, dry_run=True, allow_shrink=allow_shrink)
        with RunLock(LOCK_FILE.expanduser()):
            return _replicate(data_dir, consolidate_dir, store, dry_run=False, allow_shrink=allow_shrink)
    except AlreadyRunningError as e:
        log.error("%s", e)
        return EXIT_LOCKED
    except KeyboardInterrupt:
        log.warning("Interrumpido: la próxima vez sigue con lo que falte.")
        return EXIT_INTERRUPTED
    except (S3Error, BackupError, OSError, sqlite3.Error) as e:
        log.error("La réplica no se ha completado: %s", e)
        return EXIT_ITEMS_FAILED


def _replicate(data_dir: Path, consolidate_dir: Path | None, store: Store, *, dry_run: bool, allow_shrink: bool) -> int:
    path = db.db_path(data_dir)
    remote = store.list()
    if store.versioned() is False:
        log.warning(
            "Aviso: el bucket no tiene activado el versionado: lo que cambia (la BD, el mes en curso de ajedrez) "
            "se sustituye sin conservar la versión anterior."
        )
    index = read_index(store, remote)
    known, old_counts = index.known, index.counts
    if db.DB_FILENAME not in remote:
        old_counts = None  # no hay ninguna BD que proteger
    elif old_counts is None:
        old_counts = remote_counts(store)
    # La instantánea, antes que nada: si la BD no es válida, no se toca el
    # bucket, y los ficheros se miran después y según ella (B-015).
    db_bytes = b""
    with tempfile.TemporaryDirectory(prefix="trail-harvest-s3-") as tmp:
        source = path
        if not dry_run:
            source = Path(tmp) / db.DB_FILENAME
            snapshot_db(path, source)
            validate_db(source)
            db_bytes = source.read_bytes()
        conn = db.connect(source, readonly=True)
        try:
            registered, cited, counts = registered_hashes(conn), cited_files(conn), table_counts(conn)
            damaged = damaged_chess(conn, data_dir)
        finally:
            conn.close()
    db_sha = sha256_bytes(db_bytes)

    plan = make_plan(data_dir, consolidate_dir, registered, known, cited, damaged)
    done = {k: _entry(remote[k].size, sha, remote[k].etag) for k, sha in known.items()}
    _adopt_uploaded(index, plan, remote, done, db_bytes)
    log.info(
        "Ficheros: %d por subir (%s), %d sin cambios",
        len(plan.upload),
        _human(sum(i.size for i in plan.upload)),
        plan.same,
    )
    for rel in plan.corrupt:
        log.error("  ✗ %s: su sha256 ya no coincide con el registrado en la BD (posible corrupción); no se sube", rel)
    report_damaged(plan.damaged, lambda rel: f"{FILES}/{rel}" in remote, plan.damaged_same.__contains__)
    report_missing(plan.missing, lambda rel: f"{FILES}/{rel}" in remote, plan.unreadable)
    losses = find_losses(old_counts or {}, counts)
    refused = bool(losses) and not allow_shrink
    if losses:
        _report_losses(losses, allowed=allow_shrink)
    if refused:
        plan.upload = [i for i in plan.upload if i.key not in remote]
    to_upload = {i.key for i in plan.upload} | (set() if refused else {db.DB_FILENAME})
    reported = _report_altered(index, remote, to_upload)
    if dry_run:
        for item in plan.upload:
            log.debug("  + %s", item.key)
        log.info("[dry-run] No se ha escrito nada.")
        failed = plan.corrupt or plan.damaged or plan.missing or plan.unreadable or refused or reported
        return EXIT_ITEMS_FAILED if failed else EXIT_OK

    for key in index.altered:  # si se sube ahora, se sustituye
        done[key] = index.entries[key] | ({} if key in to_upload else {"notified": remote[key].etag})
    saved_counts = old_counts
    try:
        errors = _upload_all(store, plan.upload, done)
        db_changed = known.get(db.DB_FILENAME) != db_sha and not refused
        if db_changed:
            etag = store.put(db.DB_FILENAME, db_bytes, db_sha)
            saved_counts = counts
            done[db.DB_FILENAME] = _entry(len(db_bytes), db_sha, etag)
    finally:
        # También tras un corte: así la siguiente no repite lo ya subido.
        if done != index.entries or saved_counts != index.counts:
            new_index: dict[str, Any] = {
                "format": INDEX_FORMAT,
                "updated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "files": done,
            }
            if saved_counts is not None:
                new_index["db_counts"] = saved_counts
            data = (json.dumps(new_index, indent=1, ensure_ascii=False, sort_keys=True) + "\n").encode()
            store.put(INDEX_KEY, data, sha256_bytes(data))
    problems = len(plan.corrupt) + len(plan.damaged) + len(plan.missing) + len(plan.unreadable) + len(errors) + refused + reported
    if problems:
        log.error("Réplica hecha con %d problema(s): ver arriba", problems)
        return EXIT_ITEMS_FAILED
    log.info(
        "Réplica al día: %d ficheros subidos, BD %s",
        len(plan.upload),
        f"subida ({_human(len(db_bytes))})" if db_changed else "sin cambios",
    )
    return EXIT_OK


# --------------------------------------------------------------------------- #
# Comprobar la réplica: s3 --verify (F-056)
# --------------------------------------------------------------------------- #


def run_s3_verify(config: S3Config, *, store: Store | None = None) -> int:
    """No necesita la carpeta de datos: también sirve en otro equipo, antes de restaurar."""
    from .verify import record_verified

    log.info("s3 --verify: %s (se descarga todo; no se sube nada)", config.url)
    try:
        store = store or BotoStore(config)
        with RunLock(LOCK_FILE.expanduser()):
            problems = _verify(store)
    except AlreadyRunningError as e:
        log.error("%s", e)
        return EXIT_LOCKED
    except KeyboardInterrupt:
        log.warning("Interrumpido: la copia no se ha comprobado entera.")
        return EXIT_INTERRUPTED
    except (S3Error, OSError) as e:
        log.error("La comprobación no se ha completado: %s", e)
        return EXIT_ITEMS_FAILED
    try:
        record_verified(config.url)  # con problemas también cuenta: ya se han visto
    except OSError as e:
        log.warning("No se ha podido anotar la fecha de la comprobación: %s", e)
    if problems:
        log.error("Copia comprobada, con %d problema(s): ver arriba", problems)
        return EXIT_ITEMS_FAILED
    log.info("Todo correcto: la copia está completa y se puede recuperar.")
    return EXIT_OK


def _verify(store: Store) -> int:
    remote = store.list()
    if INDEX_KEY not in remote:
        raise S3Error(f"no hay ninguna réplica en el bucket (falta {INDEX_KEY})")
    try:
        entries: dict[str, dict[str, Any]] = _load_index(store)["files"]
    except ValueError as e:
        raise S3Error(f"{INDEX_KEY} es ilegible ({e}); lanza s3 para rehacerlo") from e
    problems = 0

    def problem(key: str, why: str) -> None:
        nonlocal problems
        problems += 1
        log.error("  ✗ %s: %s", key, why)

    for key in sorted(entries.keys() - remote.keys()):
        problem(key, "no está en el bucket")
    keys = sorted(entries.keys() & remote.keys())
    log.info("Descargando %d ficheros (%s)...", len(keys), _human(sum(remote[k].size for k in keys)))
    hashes, db_data = _download_all(store, keys, problem)
    for key, digest in sorted(hashes.items()):
        if digest == entries[key]["sha256"]:
            continue
        if key.startswith(LOGS_PREFIX):
            log.warning("  %s: no es el que se anotó al subirlo (es un log: no afecta a los datos)", key)
        else:
            problem(key, "su sha256 no es el de lo que se subió")
    if db_data is None:
        if db.DB_FILENAME not in entries:
            problem(db.DB_FILENAME, "no está en el índice")
    else:
        _verify_db(db_data, hashes, remote, problem)
    unknown = len(remote.keys() - entries.keys() - {INDEX_KEY})
    if unknown:
        log.info("%d objeto(s) del bucket no figuran en el índice: no se comprueban", unknown)
    log.info("Comprobados: %d de %d ficheros", len(hashes), len(entries))
    return problems


def _download_all(
    store: Store, keys: list[str], problem: Callable[[str, str], None]
) -> tuple[dict[str, str], bytes | None]:
    """``clave → sha256`` de lo descargado, y la BD. Con varios fallos seguidos de S3 se para."""

    def fetch(key: str) -> tuple[str, bytes | None]:
        data = store.get(key)
        return sha256_bytes(data), data if key == db.DB_FILENAME else None

    hashes: dict[str, str] = {}
    db_data: bytes | None = None
    failed = 0
    pool = ThreadPoolExecutor(max_workers=WORKERS)
    try:
        futures = {pool.submit(fetch, key): key for key in keys}
        for n, future in enumerate(as_completed(futures), 1):
            try:
                digest, data = future.result()
            except S3Error as e:
                failed += 1
                if failed >= MAX_READ_ERRORS:
                    raise
                problem(futures[future], str(e))
                continue
            hashes[futures[future]] = digest
            db_data = data if data is not None else db_data
            if n % 1000 == 0:
                log.info("  %d de %d", n, len(keys))
    finally:
        pool.shutdown(wait=True, cancel_futures=True)
    return hashes, db_data


def _verify_db(
    data: bytes, hashes: dict[str, str], remote: dict[str, Remote], problem: Callable[[str, str], None]
) -> None:
    """La BD descargada es válida, y lo que cita está en el bucket y es lo que ella dice."""
    with tempfile.TemporaryDirectory(prefix="trail-harvest-s3-") as tmp:
        path = Path(tmp) / db.DB_FILENAME
        path.write_bytes(data)
        try:
            validate_db(path)
            conn = db.connect(path, readonly=True)
            try:
                registered, cited = registered_hashes(conn), cited_files(conn)
            finally:
                conn.close()
        except (BackupError, sqlite3.Error) as e:
            problem(db.DB_FILENAME, f"no es una BD válida: {e}")
            return
    for rel in sorted(cited):
        key = f"{FILES}/{rel}"
        if key not in remote:
            problem(key, "lo cita la BD y no está en el bucket")
        elif key in hashes and rel in registered and hashes[key] != registered[rel]:
            problem(key, "su sha256 no es el que tiene la BD")
