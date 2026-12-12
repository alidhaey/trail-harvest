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


def test_incremental_stops_at_first_known_activity(sync, data_dir: Path) -> None:
    source = FakeSource(ten_activities()[6:])  # 104..101
    sync(source)
    assert _ids(data_dir, "done") == {"104", "103", "102", "101"}

    source.activities = ten_activities()  # 6 nuevas: 110..105
    source.calls.clear()
    result = sync(source)

    # Páginas de 3: [110,109,108] [107,106,105] [104 ← conocida, para]
    assert source.list_calls() == [("list", 0, 3), ("list", 3, 3), ("list", 6, 3)]
    assert result.found == 6
    assert result.downloaded == 6
    assert len(_ids(data_dir, "done")) == 10


def test_incremental_does_not_see_gaps_but_full_does(sync, data_dir: Path) -> None:
    acts = ten_activities()
    source = FakeSource([acts[0]])  # solo conocemos la más reciente (110)
    sync(source)

    source.activities = acts
    source.calls.clear()
    result = sync(source)
    assert result.found == 0  # la primera es conocida → para enseguida
    assert len(source.list_calls()) == 1

    source.calls.clear()
    result = sync(source, full=True)
    assert result.found == 9
    assert len(_ids(data_dir)) == 10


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

    # Cabeza (111 nueva, 110 conocida → para) y luego desde el offset 3.
    assert source.list_calls()[0] == ("list", 0, 3)
    assert source.list_calls()[1] == ("list", 3, 3)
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
