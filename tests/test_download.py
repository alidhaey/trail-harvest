"""Layout de ficheros, formatos y tabla ``files``."""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

from trail_harvest.collectors.garmin.models import Format
from trail_harvest.common import db

from .conftest import FakeSource, fit_bytes, make_activity


def _files(data_dir: Path, activity_id: str) -> dict[str, dict]:  # type: ignore[type-arg]
    conn = db.connect(db.db_path(data_dir), readonly=True)
    rows = conn.execute("SELECT * FROM files WHERE activity_id = ?", (activity_id,))
    out = {r["format"]: dict(r) for r in rows}
    conn.close()
    return out


def test_layout_with_all_formats(sync, data_dir: Path) -> None:
    source = FakeSource([make_activity(555, "2026-01-31", hour=23)])
    sync(source, formats=(Format.ORIGINAL, Format.GPX, Format.TCX, Format.JSON))

    act_dir = data_dir / "garmin/activities/2026/01/555"
    assert sorted(p.name for p in act_dir.iterdir()) == [
        "activity.gpx",
        "activity.json",
        "activity.tcx",
        "original.fit",
        "original.zip",
        "summary.json",
    ]
    assert (act_dir / "original.fit").read_bytes() == fit_bytes("555")
    assert json.loads((act_dir / "summary.json").read_text())["activityId"] == 555
    assert json.loads((act_dir / "activity.json").read_text())["detail"] is True

    files = _files(data_dir, "555")
    assert set(files) == {"original_zip", "original_fit", "gpx", "tcx", "json", "summary"}
    assert files["original_fit"]["rel_path"] == "garmin/activities/2026/01/555/original.fit"
    assert files["original_fit"]["size_bytes"] == len(fit_bytes("555"))
    assert len(files["gpx"]["sha256"]) == 64

    conn = db.connect(db.db_path(data_dir), readonly=True)
    row = conn.execute("SELECT * FROM activities WHERE activity_id = '555'").fetchone()
    conn.close()
    assert row["local_path"] == "garmin/activities/2026/01/555"
    assert row["start_time_local"] == "2026-01-31T23:00:00"
    assert row["start_time_utc"] == "2026-01-31T22:00:00Z"
    assert row["activity_type"] == "running"
    assert row["distance_m"] == 10000.0


def test_folder_uses_local_date_not_utc(sync, data_dir: Path) -> None:
    act = make_activity(777, "2026-01-01", hour=0)
    act["startTimeGMT"] = "2025-12-31 23:30:00"
    sync(FakeSource([act]))
    assert (data_dir / "garmin/activities/2026/01/777/original.fit").exists()


def test_unavailable_formats_do_not_fail_the_activity(sync, data_dir: Path) -> None:
    source = FakeSource([make_activity(9, "2026-03-03")])
    source.unavailable |= {("9", Format.ORIGINAL), ("9", Format.GPX)}

    result = sync(source, formats=(Format.ORIGINAL, Format.GPX))

    assert result.downloaded == 1 and result.failed == 0
    files = _files(data_dir, "9")
    assert files["original_zip"]["status"] == "unavailable"
    assert files["gpx"]["status"] == "unavailable"
    assert files["summary"]["status"] == "done"


def test_zip_with_several_files_keeps_only_zip(sync, data_dir: Path) -> None:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("a.fit", fit_bytes("1"))
        zf.writestr("b.fit", fit_bytes("2"))

    class MultiZip(FakeSource):
        def download(self, activity_id: str, fmt: Format) -> bytes:
            self.calls.append(("download", activity_id, fmt))
            return buf.getvalue()

    sync(MultiZip([make_activity(42, "2026-02-02")]))
    act_dir = data_dir / "garmin/activities/2026/02/42"
    assert (act_dir / "original.zip").exists()
    assert not (act_dir / "original.fit").exists()


def test_corrupt_zip_marks_error(sync, data_dir: Path) -> None:
    class BadZip(FakeSource):
        def download(self, activity_id: str, fmt: Format) -> bytes:
            return b"esto no es un zip"

    result = sync(BadZip([make_activity(43, "2026-02-02")]))
    assert result.failed == 1
    assert not (data_dir / "garmin/activities/2026/02/43/original.zip").exists()
