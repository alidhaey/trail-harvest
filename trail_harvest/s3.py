"""``python -m trail_harvest s3`` (F-051): réplica incremental en un bucket S3.

Contenido del bucket (``bucket`` y ``prefix`` de la sección ``[s3]``)::

    <prefix>/
    ├── files/…            ← garmin/, strava/, chess/, logs/ y consolidate/
    ├── trail-harvest.db   ← instantánea validada de la BD
    └── index.json         ← tamaño y sha256 de lo subido

Garantías:

- Solo lee la carpeta de datos (salvo su log) y nunca borra nada del bucket.
- Un original cuyo sha256 ya no coincide con el registrado en la BD no se
  sube sobre la copia buena: se informa y el código es 1.
- S3 comprueba el sha256 de cada subida, y la BD va la última: la que hay en
  el bucket solo cita ficheros ya subidos.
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
    registered_hashes,
    snapshot_db,
    validate_db,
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


def read_index(store: Store, remote: dict[str, int]) -> dict[str, str]:
    """``clave → sha256`` de lo subido, solo lo que sigue en el bucket con su tamaño."""
    if INDEX_KEY not in remote:
        return {}
    try:
        entries = json.loads(store.get(INDEX_KEY))["files"]
        return {k: e["sha256"] for k, e in entries.items() if remote.get(k) == e["size"]}
    except (ValueError, KeyError, TypeError, AttributeError):
        log.warning("El índice del bucket (%s) es ilegible: se vuelve a subir todo", INDEX_KEY)
        return {}


def make_plan(data_dir: Path, consolidate_dir: Path | None, registered: dict[str, str], known: dict[str, str]) -> Plan:
    plan = Plan()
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
            size, digest = _hash_file(path)
            expected = registered.get(rel)
            if expected is not None and expected != digest:
                plan.corrupt.append(rel)
            elif known.get(key) == digest:
                plan.same += 1
            else:
                plan.upload.append(Item(key, path, size, digest, expected))
    for rel in skipped:
        log.warning("  Se salta (enlace simbólico o fichero especial): %s", rel)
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
    store: Store | None = None,
) -> int:
    if not db.db_path(data_dir).is_file():
        log.error("No hay BD en %s: no hay nada que replicar", db.db_path(data_dir))
        return EXIT_USAGE
    log.info("s3%s: %s → s3://%s/%s", " --dry-run" if dry_run else "", data_dir, config.bucket, config.prefix)
    try:
        store = store or BotoStore(config)
        if dry_run:
            return _replicate(data_dir, consolidate_dir, store, dry_run=True)
        with RunLock(LOCK_FILE.expanduser()):
            return _replicate(data_dir, consolidate_dir, store, dry_run=False)
    except AlreadyRunningError as e:
        log.error("%s", e)
        return EXIT_LOCKED
    except KeyboardInterrupt:
        log.warning("Interrumpido: la próxima vez sigue con lo que falte.")
        return EXIT_INTERRUPTED
    except (S3Error, BackupError, OSError, sqlite3.Error) as e:
        log.error("La réplica no se ha completado: %s", e)
        return EXIT_ITEMS_FAILED


def _replicate(data_dir: Path, consolidate_dir: Path | None, store: Store, *, dry_run: bool) -> int:
    path = db.db_path(data_dir)
    remote = store.list()
    if store.versioned() is False:
        log.warning(
            "Aviso: el bucket no tiene activado el versionado: lo que cambia (la BD, el mes en curso de ajedrez) "
            "se sustituye sin conservar la versión anterior."
        )
    known = read_index(store, remote)
    conn = db.connect(path, readonly=True)
    try:
        registered = registered_hashes(conn)
    finally:
        conn.close()
    plan = make_plan(data_dir, consolidate_dir, registered, known)
    log.info(
        "Ficheros: %d por subir (%s), %d sin cambios",
        len(plan.upload),
        _human(sum(i.size for i in plan.upload)),
        plan.same,
    )
    for rel in plan.corrupt:
        log.error("  ✗ %s: su sha256 ya no coincide con el registrado en la BD (posible corrupción); no se sube", rel)
    if dry_run:
        for item in plan.upload:
            log.debug("  + %s", item.key)
        log.info("[dry-run] No se ha escrito nada.")
        return EXIT_ITEMS_FAILED if plan.corrupt else EXIT_OK

    # La instantánea, antes de subir nada: si la BD no es válida, no se toca el bucket.
    with tempfile.TemporaryDirectory(prefix="trail-harvest-s3-") as tmp:
        snapshot = Path(tmp) / db.DB_FILENAME
        snapshot_db(path, snapshot)
        validate_db(snapshot)
        db_bytes = snapshot.read_bytes()
    db_sha = sha256_bytes(db_bytes)

    done: dict[str, dict[str, Any]] = {k: {"size": remote[k], "sha256": sha} for k, sha in known.items()}
    before = dict(done)
    try:
        errors = _upload_all(store, plan.upload, done)
        db_changed = known.get(db.DB_FILENAME) != db_sha
        if db_changed:
            store.put(db.DB_FILENAME, db_bytes, db_sha)
            done[db.DB_FILENAME] = {"size": len(db_bytes), "sha256": db_sha}
    finally:
        # También tras un corte: así la siguiente no repite lo ya subido.
        if done != before:
            index = {
                "format": INDEX_FORMAT,
                "updated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "files": done,
            }
            data = (json.dumps(index, indent=1, ensure_ascii=False, sort_keys=True) + "\n").encode()
            store.put(INDEX_KEY, data, sha256_bytes(data))
    problems = len(plan.corrupt) + len(errors)
    if problems:
        log.error("Réplica hecha con %d problema(s): ver arriba", problems)
        return EXIT_ITEMS_FAILED
    log.info(
        "Réplica al día: %d ficheros subidos, BD %s",
        len(plan.upload),
        f"subida ({_human(len(db_bytes))})" if db_changed else "sin cambios",
    )
    return EXIT_OK
