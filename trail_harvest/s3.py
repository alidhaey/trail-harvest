"""``python -m trail_harvest s3`` (F-051): réplica incremental en un bucket S3.

Contenido del bucket (``bucket`` y ``prefix`` de la sección ``[s3]``)::

    <prefix>/
    ├── files/…            ← garmin/, strava/, chess/, logs/ y consolidate/
    ├── trail-harvest.db   ← instantánea validada de la BD
    └── index.json         ← tamaño y sha256 de lo subido, y recuentos de la BD

Garantías:

- Solo lee la carpeta de datos (salvo su log) y nunca borra nada del bucket.
- Un original cuyo sha256 ya no coincide con el registrado en la BD no se
  sube sobre la copia buena: se informa y el código es 1.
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
- Si se corta, la siguiente ejecución sigue con lo que falte.

Las credenciales son las normales de AWS (``~/.aws``, entorno o role): aquí
no se guarda ninguna. ``boto3`` es opcional y solo se importa al usarlo.
"""

from __future__ import annotations

import base64
import json
import logging
import sqlite3
import tempfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from .backup import (
    MIRROR_DIRS,
    BackupError,
    _hash_file,
    _human,
    _walk,
    cited_files,
    registered_hashes,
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


class Store(Protocol):
    """Lo que la réplica necesita del bucket. Las claves son relativas al prefijo."""

    def list(self) -> dict[str, int]: ...
    def get(self, key: str) -> bytes: ...
    def put(self, key: str, data: bytes, sha256: str) -> None: ...
    def versioned(self) -> bool | None: ...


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

    def list(self) -> dict[str, int]:
        found: dict[str, int] = {}
        try:
            for page in self._client.get_paginator("list_objects_v2").paginate(Bucket=self._bucket, Prefix=self._prefix):
                for obj in page.get("Contents", []):
                    found[obj["Key"][len(self._prefix) :]] = obj["Size"]
        except self._errors as e:
            raise S3Error(f"no se puede listar s3://{self._bucket}/{self._prefix}: {e}") from e
        return found

    def get(self, key: str) -> bytes:
        try:
            body: bytes = self._client.get_object(Bucket=self._bucket, Key=self._prefix + key)["Body"].read()
        except self._errors as e:
            raise S3Error(f"no se puede leer {key}: {e}") from e
        return body

    def put(self, key: str, data: bytes, sha256: str) -> None:
        checksum = base64.b64encode(bytes.fromhex(sha256)).decode()
        try:
            self._client.put_object(Bucket=self._bucket, Key=self._prefix + key, Body=data, ChecksumSHA256=checksum)
        except self._errors as e:
            raise S3Error(f"no se puede subir {key}: {e}") from e

    def versioned(self) -> bool | None:
        try:
            return self._client.get_bucket_versioning(Bucket=self._bucket).get("Status") == "Enabled"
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
    missing: list[str] = field(default_factory=list)  # los cita la BD y no están en los datos
    unreadable: dict[str, str] = field(default_factory=dict)  # fichero → motivo


def read_index(store: Store, remote: dict[str, int]) -> tuple[dict[str, str], Counts | None]:
    """``clave → sha256`` de lo subido, solo lo que sigue en el bucket con su
    tamaño, y los recuentos de la BD subida (``None`` si no están)."""
    if INDEX_KEY not in remote:
        return {}, None
    try:
        index = json.loads(store.get(INDEX_KEY))
        known = {k: e["sha256"] for k, e in index["files"].items() if remote.get(k) == e["size"]}
    except (ValueError, KeyError, TypeError, AttributeError):
        log.warning("El índice del bucket (%s) es ilegible: se vuelve a subir todo", INDEX_KEY)
        return {}, None
    try:
        counts = {t: {s: int(n) for s, n in by.items()} for t, by in index["db_counts"].items()}
    except (ValueError, KeyError, TypeError, AttributeError):
        counts = None
    return known, counts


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
) -> Plan:
    plan = Plan()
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
            elif known.get(key) == digest:
                plan.same += 1
            else:
                plan.upload.append(Item(key, path, size, digest, expected))
    for rel in skipped:
        log.warning("  Se salta (enlace simbólico o fichero especial): %s", rel)
    plan.missing = sorted(cited - seen)
    return plan


def _upload(store: Store, item: Item) -> tuple[int, str]:
    # Lo que se lee ahora es un fichero entero (las escrituras son atómicas y
    # los logs solo crecen), pero puede haber cambiado desde el plan.
    data = item.path.read_bytes()
    digest = sha256_bytes(data)
    if item.expected is not None and digest != item.expected:
        raise OSError("su sha256 ya no coincide con el registrado")
    store.put(item.key, data, digest)
    return len(data), digest


def _upload_all(store: Store, items: list[Item], done: dict[str, dict[str, Any]]) -> list[str]:
    """Sube en paralelo y anota en ``done``. Un fichero ilegible no para el resto; un error de S3, sí."""
    errors: list[str] = []
    pool = ThreadPoolExecutor(max_workers=WORKERS)
    try:
        futures = {pool.submit(_upload, store, item): item for item in items}
        for n, future in enumerate(as_completed(futures), 1):
            item = futures[future]
            try:
                size, digest = future.result()
            except OSError as e:
                log.error("  ✗ %s: %s", item.key, e)
                errors.append(item.key)
                continue
            done[item.key] = {"size": size, "sha256": digest}
            log.debug("  + %s", item.key)
            if n % 500 == 0:
                log.info("  %d de %d ficheros", n, len(items))
    finally:
        pool.shutdown(wait=True, cancel_futures=True)
    return errors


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
    known, indexed = read_index(store, remote)
    old_counts = indexed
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
        finally:
            conn.close()
    db_sha = sha256_bytes(db_bytes)

    plan = make_plan(data_dir, consolidate_dir, registered, known, cited)
    log.info(
        "Ficheros: %d por subir (%s), %d sin cambios",
        len(plan.upload),
        _human(sum(i.size for i in plan.upload)),
        plan.same,
    )
    for rel in plan.corrupt:
        log.error("  ✗ %s: su sha256 ya no coincide con el registrado en la BD (posible corrupción); no se sube", rel)
    report_missing(plan.missing, lambda rel: f"{FILES}/{rel}" in remote, plan.unreadable)
    losses = find_losses(old_counts or {}, counts)
    refused = bool(losses) and not allow_shrink
    if losses:
        _report_losses(losses, allowed=allow_shrink)
    if dry_run:
        for item in plan.upload:
            log.debug("  + %s", item.key)
        log.info("[dry-run] No se ha escrito nada.")
        return EXIT_ITEMS_FAILED if plan.corrupt or plan.missing or plan.unreadable or refused else EXIT_OK

    if refused:
        plan.upload = [i for i in plan.upload if i.key not in remote]

    done: dict[str, dict[str, Any]] = {k: {"size": remote[k], "sha256": sha} for k, sha in known.items()}
    before = dict(done)
    saved_counts = old_counts
    try:
        errors = _upload_all(store, plan.upload, done)
        db_changed = known.get(db.DB_FILENAME) != db_sha and not refused
        if db_changed:
            store.put(db.DB_FILENAME, db_bytes, db_sha)
            saved_counts = counts
            done[db.DB_FILENAME] = {"size": len(db_bytes), "sha256": db_sha}
    finally:
        # También tras un corte: así la siguiente no repite lo ya subido.
        if done != before or saved_counts != indexed:
            index: dict[str, Any] = {
                "format": INDEX_FORMAT,
                "updated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "files": done,
            }
            if saved_counts is not None:
                index["db_counts"] = saved_counts
            data = (json.dumps(index, indent=1, ensure_ascii=False, sort_keys=True) + "\n").encode()
            store.put(INDEX_KEY, data, sha256_bytes(data))
    problems = len(plan.corrupt) + len(plan.missing) + len(plan.unreadable) + len(errors) + refused
    if problems:
        log.error("Réplica hecha con %d problema(s): ver arriba", problems)
        return EXIT_ITEMS_FAILED
    log.info(
        "Réplica al día: %d ficheros subidos, BD %s",
        len(plan.upload),
        f"subida ({_human(len(db_bytes))})" if db_changed else "sin cambios",
    )
    return EXIT_OK
