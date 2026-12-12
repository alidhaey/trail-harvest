"""Base común de los recolectores (``common/runner.py``), con un recolector mínimo.

Garmin y Strava ya la prueban de principio a fin; aquí se cubre lo que un
recolector nuevo necesita saber: que basta con el listado (sin cola de
descarga), cómo se clasifica la parada y qué queda en ``sync_runs``.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from trail_harvest.collectors.garmin.models import Format as GarminFormat
from trail_harvest.common import db, runner
from trail_harvest.common.fsutil import AlreadyRunningError, RunLock
from trail_harvest.common.pacing import Pacer, RetryingCaller, TransientError

from .conftest import FakeClock, FakeSleep


class FakeAuthError(Exception):
    pass


class FakeSourceError(Exception):
    pass


@dataclass(frozen=True)
class Options:
    data_dir: Path
    dry_run: bool = False
    limit: int | None = None
    since: Any = None
    until: Any = None
    full: bool = False
    min_delay: float = 1.0
    max_delay: float = 1.0
    batch_size: int = 50
    batch_pause_min: float = 10.0
    batch_pause_max: float = 10.0
    max_cooldowns: int = 0
    max_attempts: int = 5
    request_delay_min: float = 0.0
    request_delay_max: float = 0.0
    cooldown_min: float = 60.0
    cooldown_max: float = 60.0
    max_pace_factor: float = 16.0
    speedup_after: int = 50

    def args_for_log(self) -> dict[str, Any]:
        return {"dry_run": self.dry_run}


class ListOnly(runner.Collector):
    """Como serán los de ajedrez: el listado ya trae el dato entero."""

    source = "fake"
    service = "Fake"
    lock_filename = ".lock-fake"
    auth_error = FakeAuthError
    source_error = FakeSourceError

    def new_result(self, mode: str) -> runner.RunResult:
        return runner.RunResult(mode=mode)

    def auth_message(self, exc: BaseException) -> str:
        return f"sin sesión de Fake: {exc}"

    def dry_listing(self, conn: Any, source: Any, caller: RetryingCaller, result: runner.RunResult) -> None:
        result.found = len(caller(source.items, "listado"))

    def listing_phase(
        self, conn: sqlite3.Connection, source: Any, caller: RetryingCaller, result: runner.RunResult
    ) -> None:
        items = caller(source.items, "listado")
        with conn:
            db.set_state(conn, self.source, "cursor", str(len(items)))
        result.found = len(items)

    def download_phase(self, conn: Any, source: Any, caller: Any, result: Any, clock: Any) -> None:
        return None  # no hay cola

    def remaining(self, conn: sqlite3.Connection) -> int:
        return 0

    def download(self, source: Any, caller: RetryingCaller, row: sqlite3.Row) -> Any:
        raise AssertionError("no hay cola")

    def report_dry_run(self, result: runner.RunResult, queued: list[sqlite3.Row]) -> None:
        pass

    def per_item_estimate(self, pacer: Pacer, measured: float | None) -> float:
        return 1.0


class FakeItems:
    def __init__(self, n: int = 3, error: BaseException | None = None) -> None:
        self.n = n
        self.error = error

    def items(self) -> list[int]:
        if self.error is not None:
            raise self.error
        return list(range(self.n))


def _run(data_dir: Path, source: FakeItems, **opts: Any) -> runner.RunResult:
    return runner.run(
        ListOnly(Options(data_dir=data_dir, **opts)),
        lambda: source,
        sleep=FakeSleep(),
        clock=FakeClock(),
    )


def _last_run(data_dir: Path) -> sqlite3.Row:
    conn = db.connect(db.db_path(data_dir))
    try:
        return conn.execute("SELECT * FROM sync_runs ORDER BY id DESC LIMIT 1").fetchone()
    finally:
        conn.close()


def test_list_only_collector_records_run(tmp_path: Path) -> None:
    result = _run(tmp_path, FakeItems(3))
    assert (result.exit_code, result.found, result.remaining) == (runner.EXIT_OK, 3, 0)
    row = _last_run(tmp_path)
    assert (row["source"], row["found"], row["exit_code"], row["stopped_reason"]) == ("fake", 3, 0, None)
    conn = db.connect(db.db_path(tmp_path))
    assert db.get_state(conn, "fake", "cursor") == "3"
    assert db.get_state(conn, "fake", runner.STATE_PACE_FACTOR) == "1"
    conn.close()


def test_dry_run_writes_nothing(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    result = _run(data_dir, FakeItems(2), dry_run=True)
    assert (result.mode, result.found) == ("dry-run", 2)
    assert not data_dir.exists()


@pytest.mark.parametrize(
    ("error", "reason", "code"),
    [
        (FakeAuthError("caducada"), "auth_required", runner.EXIT_AUTH),
        (FakeSourceError("400"), "source_error", runner.EXIT_ITEMS_FAILED),
        (TransientError("caído"), "server_error", runner.EXIT_TEMPFAIL),
        (KeyboardInterrupt(), "interrupted", runner.EXIT_INTERRUPTED),
        (ValueError("bug"), "crash: ValueError", runner.EXIT_ITEMS_FAILED),
    ],
)
def test_classify_stop(tmp_path: Path, error: BaseException, reason: str, code: int) -> None:
    result = _run(tmp_path, FakeItems(error=error))
    assert (result.stopped_reason, result.exit_code) == (reason, code)
    row = _last_run(tmp_path)
    assert (row["stopped_reason"], row["exit_code"]) == (reason, code)


def test_own_lock_file(tmp_path: Path) -> None:
    with RunLock(tmp_path / ".lock"):  # el de Garmin no le afecta
        assert _run(tmp_path, FakeItems(1)).exit_code == runner.EXIT_OK
    with RunLock(tmp_path / ".lock-fake"), pytest.raises(AlreadyRunningError):
        _run(tmp_path, FakeItems(1))


def test_parse_formats() -> None:
    assert runner.parse_formats(["original,gpx", "json", "gpx"], GarminFormat) == (
        GarminFormat.ORIGINAL,
        GarminFormat.GPX,
        GarminFormat.JSON,
    )
    with pytest.raises(ValueError):
        runner.parse_formats([" , "], GarminFormat)
    with pytest.raises(ValueError):
        runner.parse_formats(["fit"], GarminFormat)
