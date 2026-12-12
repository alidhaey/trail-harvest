"""BD, escritura atómica, lock y redacción de logs."""

from __future__ import annotations

import logging
import sqlite3
from pathlib import Path
from unittest import mock

import pytest

from trail_harvest.common import db
from trail_harvest.common.fsutil import (
    AlreadyRunningError,
    RunLock,
    atomic_write_bytes,
    remove_stale_tmp,
)
from trail_harvest.common.logging_setup import RedactingFilter, redact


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
