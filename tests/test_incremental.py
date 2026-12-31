"""Parada incremental, --full y reanudación del backfill."""

from __future__ import annotations

from datetime import date
from pathlib import Path

from trail_harvest.collectors.garmin.client import ServerError
from trail_harvest.collectors.garmin.sync import (
    EXIT_TEMPFAIL,
    STATE_BACKFILL_COMPLETE,
    STATE_BACKFILL_OFFSET,
)
from trail_harvest.common import db

from .conftest import FakeSource, make_activity, ten_activities


def _ids(data_dir: Path, status: str | None = None) -> set[str]:
    conn = db.connect(db.db_path(data_dir), readonly=True)
    sql = "SELECT activity_id FROM activities"
    rows = conn.execute(sql + (" WHERE status = ?" if status else ""), (status,) if status else ())
    out = {r[0] for r in rows}
    conn.close()
    return out


def test_incremental_stops_after_the_overlap_window(sync, data_dir: Path) -> None:
    old = [make_activity(n, f"2026-0{n}-01") for n in (4, 3, 2, 1)]
    source = FakeSource([make_activity(5, "2026-05-01"), *old])
    sync(source)
    assert _ids(data_dir, "done") == {"5", "4", "3", "2", "1"}

    source.activities = [make_activity(6, "2026-05-02"), *source.activities]
    source.calls.clear()
    result = sync(source)

    # Páginas de 3: [6, 5 ← conocida, 4] [3 ← a más de 30 días de la 5, para]
    assert source.list_calls() == [("list", 0, 3), ("list", 3, 3)]
    assert (result.found, result.downloaded) == (1, 1)


def test_incremental_finds_an_activity_uploaded_late(sync, data_dir: Path) -> None:
    first, late, last = make_activity(1, "2026-05-01"), make_activity(2, "2026-05-02"), make_activity(3, "2026-05-20")
    source = FakeSource([last, first])
    sync(source)

    source.activities = [last, late, first]
    result = sync(source)

    assert (result.found, result.downloaded) == (1, 1)
    assert "2" in _ids(data_dir, "done")


def test_beyond_the_overlap_only_full_finds_it(sync, data_dir: Path) -> None:
    source = FakeSource([make_activity(3, "2026-05-20")])
    sync(source)

    source.activities.append(make_activity(1, "2026-04-01"))
    assert sync(source).found == 0
    assert sync(source, full=True).found == 1


def test_unfinished_backfill_is_not_walked_by_the_incremental(sync, data_dir: Path) -> None:
    """Con solo lo más reciente conocido, para al salir de la ventana aunque no conozca nada más."""
    history = [make_activity(100 - n, f"2025-{12 - n:02d}-01") for n in range(12)]
    source = FakeSource(history[:1])
    sync(source)

    source.activities = history
    source.calls.clear()
    assert sync(source).found == 1  # la del 1 de noviembre, a 30 días
    assert len(source.list_calls()) == 1


def test_full_resumes_backfill_from_saved_offset(sync, data_dir: Path) -> None:
    source = FakeSource(ten_activities())
    # Primera página bien; la segunda falla siempre → se agota el backoff
    original = source.list_activities

    def flaky(start, limit, since, until):  # type: ignore[no-untyped-def]
        if start == 3:
            raise ServerError("503")
        return original(start, limit, since, until)

    source.list_activities = flaky  # type: ignore[method-assign]
    result = sync(source, full=True, limit=0)
    assert result.exit_code == EXIT_TEMPFAIL
    assert result.found == 3  # la primera página quedó guardada

    conn = db.connect(db.db_path(data_dir), readonly=True)
    assert db.get_state(conn, "garmin", STATE_BACKFILL_OFFSET) == "3"
    conn.close()

    # Llega una actividad nueva y Garmin vuelve a funcionar.
    source.list_activities = original  # type: ignore[method-assign]
    source.activities = [make_activity(111, "2026-05-11"), *ten_activities()]
    source.calls.clear()
    result = sync(source, full=True, limit=0)

    # Primero lo reciente, desde el principio, y luego desde el offset 3.
    assert source.list_calls()[0] == ("list", 0, 3)
    assert ("list", 3, 3) in source.list_calls()
    assert result.found == 8  # 111 + 107..101
    assert len(_ids(data_dir)) == 11

    conn = db.connect(db.db_path(data_dir), readonly=True)
    assert db.get_state(conn, "garmin", STATE_BACKFILL_OFFSET) is None
    assert db.get_state(conn, "garmin", STATE_BACKFILL_COMPLETE) == "1"
    conn.close()


def test_since_until_filters_listing_and_queue(sync, data_dir: Path) -> None:
    source = FakeSource(ten_activities())
    result = sync(source, full=True, since=date(2026, 5, 3), until=date(2026, 5, 5))
    assert result.found == 3
    assert _ids(data_dir, "done") == {"105", "104", "103"}


def test_limit_zero_only_lists(sync, data_dir: Path) -> None:
    source = FakeSource(ten_activities())
    result = sync(source, limit=0)
    assert result.found == 10
    assert result.downloaded == 0
    assert source.download_calls() == []
    assert _ids(data_dir, "pending") == {str(100 + n) for n in range(1, 11)}
