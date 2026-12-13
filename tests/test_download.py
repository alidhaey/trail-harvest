"""Layout de ficheros, formatos y tabla ``files``."""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

from trail_harvest.collectors.garmin.client import SourceError
from trail_harvest.collectors.garmin.models import Format
from trail_harvest.common import db

from .conftest import FakeSource, fit_bytes, gpx_bytes, make_activity, zip_of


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


# --- F-020: original GPX/TCX dentro del zip --------------------------------- #


def test_zip_with_single_gpx_extracts_original_gpx(sync, data_dir: Path) -> None:
    """Actividad de Runtastic importada en Garmin: el zip solo trae un GPX."""
    source = FakeSource([make_activity(7258, "2016-05-01", type_key="cycling")])
    source.originals["7258"] = zip_of({"7258_ACTIVITY.gpx": gpx_bytes("7258")})

    result = sync(source)

    assert result.downloaded == 1 and result.failed == 0
    act_dir = data_dir / "garmin/activities/2016/05/7258"
    assert sorted(p.name for p in act_dir.iterdir()) == ["original.gpx", "original.zip", "summary.json"]
    assert (act_dir / "original.gpx").read_bytes() == gpx_bytes("7258")
    files = _files(data_dir, "7258")
    assert set(files) == {"original_zip", "original_gpx", "summary"}
    assert files["original_gpx"]["rel_path"] == "garmin/activities/2016/05/7258/original.gpx"
    assert files["original_gpx"]["size_bytes"] == len(gpx_bytes("7258"))
    assert files["original_gpx"]["status"] == "done"


def test_original_gpx_does_not_replace_garmin_gpx_export(sync, data_dir: Path) -> None:
    """``original_gpx`` (el fichero subido) y ``gpx`` (exportación de Garmin) conviven."""
    source = FakeSource([make_activity(7259, "2016-05-02")])
    source.originals["7259"] = zip_of({"7259_ACTIVITY.gpx": gpx_bytes("7259")})

    sync(source, formats=(Format.ORIGINAL, Format.GPX))

    act_dir = data_dir / "garmin/activities/2016/05/7259"
    assert (act_dir / "original.gpx").read_bytes() == gpx_bytes("7259")
    assert (act_dir / "activity.gpx").read_bytes() == b"<gpx id='7259'/>"
    files = _files(data_dir, "7259")
    assert files["original_gpx"]["rel_path"].endswith("/original.gpx")
    assert files["gpx"]["rel_path"].endswith("/activity.gpx")
    assert files["original_gpx"]["sha256"] != files["gpx"]["sha256"]


def test_zip_with_single_tcx_extracts_original_tcx(sync, data_dir: Path) -> None:
    tcx = b'<?xml version="1.0"?><TrainingCenterDatabase/>'
    source = FakeSource([make_activity(61, "2016-06-01")])
    source.originals["61"] = zip_of({"61_ACTIVITY.TCX": tcx})  # extensión en mayúsculas

    sync(source)

    act_dir = data_dir / "garmin/activities/2016/06/61"
    assert (act_dir / "original.tcx").read_bytes() == tcx
    assert set(_files(data_dir, "61")) == {"original_zip", "original_tcx", "summary"}


def test_zip_with_other_single_file_keeps_only_zip(sync, data_dir: Path) -> None:
    source = FakeSource([make_activity(62, "2016-06-02")])
    source.originals["62"] = zip_of({"62_ACTIVITY.csv": b"a,b\n"})

    sync(source)

    act_dir = data_dir / "garmin/activities/2016/06/62"
    assert sorted(p.name for p in act_dir.iterdir()) == ["original.zip", "summary.json"]


def test_zip_with_gpx_and_fit_keeps_only_zip(sync, data_dir: Path) -> None:
    source = FakeSource([make_activity(63, "2016-06-03")])
    source.originals["63"] = zip_of({"a.gpx": gpx_bytes("63"), "a.fit": fit_bytes("63")})

    sync(source)

    act_dir = data_dir / "garmin/activities/2016/06/63"
    assert sorted(p.name for p in act_dir.iterdir()) == ["original.zip", "summary.json"]


def test_loose_gpx_without_zip_is_saved_as_original_gpx(sync, data_dir: Path) -> None:
    """Si Garmin entregara el GPX sin comprimir, se guarda tal cual (como el FIT suelto)."""
    source = FakeSource([make_activity(64, "2016-06-04")])
    source.originals["64"] = b"\xef\xbb\xbf\n" + gpx_bytes("64")  # con BOM y salto de línea

    result = sync(source)

    assert result.downloaded == 1 and result.failed == 0
    act_dir = data_dir / "garmin/activities/2016/06/64"
    assert sorted(p.name for p in act_dir.iterdir()) == ["original.gpx", "summary.json"]
    assert (act_dir / "original.gpx").read_bytes() == source.originals["64"]
    assert set(_files(data_dir, "64")) == {"original_gpx", "summary"}


def test_loose_tcx_without_zip_is_saved_as_original_tcx(sync, data_dir: Path) -> None:
    tcx = b'<?xml version="1.0"?>\n<TrainingCenterDatabase xmlns="x"/>'
    source = FakeSource([make_activity(65, "2016-06-05")])
    source.originals["65"] = tcx

    sync(source)

    assert (data_dir / "garmin/activities/2016/06/65/original.tcx").read_bytes() == tcx
    assert set(_files(data_dir, "65")) == {"original_tcx", "summary"}


def test_loose_gpx_is_reused_when_retrying(sync, data_dir: Path) -> None:
    source = FakeSource([make_activity(66, "2016-06-06")])
    source.originals["66"] = gpx_bytes("66")
    source.detail_errors["66"].append(SourceError("detalle roto"))
    assert sync(source, formats=(Format.ORIGINAL, Format.JSON)).failed == 1
    assert (data_dir / "garmin/activities/2016/06/66/original.gpx").exists()

    source.calls.clear()
    assert sync(source, formats=(Format.ORIGINAL, Format.JSON)).downloaded == 1
    assert ("download", "66", Format.ORIGINAL) not in source.calls  # no se vuelve a pedir
    assert set(_files(data_dir, "66")) == {"original_gpx", "json", "summary"}


def test_other_xml_is_still_an_invalid_original(sync, data_dir: Path) -> None:
    source = FakeSource([make_activity(67, "2016-06-07")])
    source.originals["67"] = b"<html><body>Error</body></html>"

    assert sync(source).failed == 1
    assert not list((data_dir / "garmin/activities/2016/06/67").glob("original.*"))
