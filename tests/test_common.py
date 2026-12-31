"""BD, escritura atómica, lock y redacción de logs."""

from __future__ import annotations

import logging
import multiprocessing
import os
import sqlite3
from pathlib import Path
from typing import Any
from unittest import mock

import pytest

from trail_harvest.common import db
from trail_harvest.common.fsutil import (
    AlreadyRunningError,
    RunLock,
    atomic_write_bytes,
    remove_stale_tmp,
)
from trail_harvest.common.logging_setup import RedactingFilter, redact, setup_logging


def test_migrate_sets_user_version_and_is_idempotent(tmp_path: Path) -> None:
    conn = db.connect(tmp_path / "x.db")
    assert db.get_schema_version(conn) == 0
    assert db.migrate(conn) == db.SCHEMA_VERSION
    assert db.migrate(conn) == db.SCHEMA_VERSION
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"activities", "files", "sync_runs", "sync_state"} <= tables


def test_schema_newer_than_code_is_rejected(tmp_path: Path) -> None:
    conn = db.connect(tmp_path / "x.db")
    conn.execute(f"PRAGMA user_version = {db.SCHEMA_VERSION + 1}")
    with pytest.raises(db.SchemaTooNewError):
        db.migrate(conn)


def test_readonly_connection_cannot_write(tmp_path: Path) -> None:
    path = tmp_path / "x.db"
    db.migrate(db.connect(path))
    ro = db.connect(path, readonly=True)
    with pytest.raises(sqlite3.OperationalError):
        ro.execute("INSERT INTO sync_state VALUES ('g','k','v','t')")


def test_atomic_write_leaves_no_partial_file_on_failure(tmp_path: Path) -> None:
    target = tmp_path / "d" / "f.bin"
    atomic_write_bytes(target, b"viejo")
    with mock.patch("os.replace", side_effect=KeyboardInterrupt), pytest.raises(KeyboardInterrupt):
        atomic_write_bytes(target, b"nuevo")
    assert target.read_bytes() == b"viejo"
    assert [p.name for p in target.parent.iterdir()] == ["f.bin"]


def test_remove_stale_tmp(tmp_path: Path) -> None:
    d = tmp_path / "act"
    d.mkdir()
    (d / ".original.zip.abc.tmp").write_bytes(b"x")
    (d / "summary.json").write_bytes(b"{}")
    assert remove_stale_tmp(d) == 1
    assert [p.name for p in d.iterdir()] == ["summary.json"]


def test_run_lock_is_exclusive(tmp_path: Path) -> None:
    with RunLock(tmp_path / ".lock"):
        with pytest.raises(AlreadyRunningError):
            RunLock(tmp_path / ".lock").acquire()
    with RunLock(tmp_path / ".lock"):
        pass  # liberado: se puede volver a coger


def test_redaction() -> None:
    jwt = "eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiIxIn0.c2lnbmF0dXJl"
    assert jwt not in redact(f"Authorization: Bearer {jwt}")
    assert "s3cret" not in redact('{"password": "s3cret"}')
    assert "abc123" not in redact("di_refresh_token=abc123 ok")
    assert redact("actividad 123 descargada") == "actividad 123 descargada"


def test_redacting_filter_on_record() -> None:
    record = logging.LogRecord("x", logging.INFO, "f", 1, "token=%s", ("abc",), None)
    RedactingFilter().filter(record)
    assert "abc" not in record.getMessage()


# ---- varios procesos a la vez (B-023) ------------------------------------------- #


def _open_and_migrate(path: Path, barrier: Any, results: Any) -> None:
    barrier.wait(timeout=30)
    try:
        conn = db.connect(path)
        results.put(db.migrate(conn))
        conn.close()
    except Exception as e:  # noqa: BLE001 - es lo que se comprueba
        results.put(f"{type(e).__name__}: {e}")


@pytest.mark.parametrize("version", [0, 1])
def test_several_processes_create_or_migrate_the_database(tmp_path: Path, version: int) -> None:
    context = multiprocessing.get_context("spawn")
    barrier, results = context.Barrier(4), context.Queue()
    path = tmp_path / "x.db"
    if version:
        conn = sqlite3.connect(path)
        conn.executescript(f"{db.MIGRATIONS[0]}; PRAGMA user_version = 1;")
        conn.close()
    processes = [context.Process(target=_open_and_migrate, args=(path, barrier, results)) for _ in range(4)]
    for p in processes:
        p.start()
    assert [results.get(timeout=60) for _ in processes] == [db.SCHEMA_VERSION] * 4
    for p in processes:
        p.join(timeout=30)


def test_failed_migration_leaves_the_previous_version(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    broken = "CREATE TABLE half (x);\nCREATE TABLE activities (x);"
    monkeypatch.setattr(db, "MIGRATIONS", [db.MIGRATIONS[0], broken])
    monkeypatch.setattr(db, "SCHEMA_VERSION", 2)
    conn = db.connect(tmp_path / "x.db")
    with pytest.raises(sqlite3.OperationalError, match="already exists"):
        db.migrate(conn)
    assert db.get_schema_version(conn) == 1
    assert not conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'half'").fetchone()
    conn.close()


# ---- carpeta de datos privada (F-055) -------------------------------------------- #


@pytest.mark.parametrize("first", ["log", "db", "lock"])
def test_new_data_folder_is_private_whatever_creates_it(tmp_path: Path, first: str) -> None:
    data = tmp_path / "parent" / "data"
    old = os.umask(0o022)
    try:
        if first == "log":
            setup_logging(verbose=False, log_dir=data / "logs")
            setup_logging(verbose=False, log_dir=None)  # cierra el fichero
        elif first == "db":
            db.connect(db.db_path(data)).close()
        else:
            with RunLock(data / ".lock"):
                pass
    finally:
        os.umask(old)
    assert data.stat().st_mode & 0o777 == 0o700
    assert data.parent.stat().st_mode & 0o777 == 0o755


def test_existing_data_folder_keeps_its_permissions(tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir()
    data.chmod(0o750)
    db.connect(db.db_path(data)).close()
    assert data.stat().st_mode & 0o777 == 0o750
