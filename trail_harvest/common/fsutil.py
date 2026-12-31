"""Escritura atómica de ficheros y lock de ejecución."""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import secrets
from pathlib import Path
from types import TracebackType
from typing import Any

TMP_SUFFIX = ".tmp"


def make_private_dir(path: Path) -> None:
    """Crea la carpeta de datos, solo para su dueño (``0700``), si no existe (F-055).

    Basta con cerrar la carpeta raíz: nadie más llega a lo que hay dentro. Si
    ya existe no se le cambian los permisos: puede estar compartida a
    propósito. ``verify`` avisa.
    """
    path.mkdir(mode=0o700, parents=True, exist_ok=True)


def _fsync_dir(directory: Path) -> None:
    """Persiste en disco la entrada de directorio tras un rename."""
    with contextlib.suppress(OSError):
        fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def atomic_write_bytes(path: Path, data: bytes, *, mode: int | None = None) -> None:
    """Escribe ``data`` en ``path`` de forma atómica.

    Se escribe en un temporal del mismo directorio, se hace fsync y se
    renombra sobre el destino. Un lector (o una ejecución interrumpida) nunca
    ve un fichero a medias: o está el antiguo, o el nuevo completo.

    ``mode`` (p. ej. ``0o600`` para secretos) se aplica al crear el temporal,
    así el contenido nunca existe en disco con permisos más abiertos.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(6)}{TMP_SUFFIX}")
    try:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(tmp, flags, 0o666 if mode is None else mode)
        if mode is not None:
            os.fchmod(fd, mode)  # por si el umask recortó algo
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        # BaseException: también un Ctrl+C a mitad de escritura limpia el temporal.
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise
    _fsync_dir(path.parent)


def atomic_write_json(path: Path, obj: Any) -> None:
    """Serializa ``obj`` como JSON legible (UTF-8, claves ordenadas)."""
    text = json.dumps(obj, indent=2, ensure_ascii=False, sort_keys=True) + "\n"
    atomic_write_bytes(path, text.encode("utf-8"))


def remove_stale_tmp(directory: Path) -> int:
    """Borra temporales huérfanos de ejecuciones interrumpidas. Devuelve cuántos."""
    if not directory.is_dir():
        return 0
    removed = 0
    for entry in directory.iterdir():
        if entry.name.startswith(".") and entry.name.endswith(TMP_SUFFIX):
            with contextlib.suppress(OSError):
                entry.unlink()
                removed += 1
    return removed


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class AlreadyRunningError(RuntimeError):
    """Otra ejecución tiene el lock del directorio de datos."""


class RunLock:
    """Lock exclusivo no bloqueante (``flock``) sobre un fichero.

    Evita que dos ejecuciones de cron trabajen a la vez sobre el mismo
    data-dir. El kernel libera el lock si el proceso muere.
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        self._fd: int | None = None

    def acquire(self) -> None:
        make_private_dir(self.path.parent)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as e:
            os.close(fd)
            raise AlreadyRunningError(
                f"Ya hay otra ejecución en curso (lock: {self.path})"
            ) from e
        os.ftruncate(fd, 0)
        os.write(fd, f"{os.getpid()}\n".encode())
        self._fd = fd

    def release(self) -> None:
        if self._fd is not None:
            with contextlib.suppress(OSError):
                fcntl.flock(self._fd, fcntl.LOCK_UN)
            os.close(self._fd)
            self._fd = None

    def __enter__(self) -> RunLock:
        self.acquire()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.release()
